"""Advisory, scope-local tool statistics. Never replay model arguments or text."""

import hashlib
import json
import re
import sqlite3

# Only these built-ins have reviewed meanings. A newly installed tool is not
# eligible for cross-job suggestions just because its name passes a regex.
_TOOLS = frozenset(
    {
        "read_file",
        "table_stats",
        "transform_table",
        "write_file",
        "write_table",
        "python_solve",
        "docker_python",
    }
)
_TASKS = (
    ("transform", r"筛选|过滤|排序|升序|降序|选列|提取列"),
    ("stats", r"统计|分组|平均|求和|总计|汇总|合计|中位数"),
    ("compute", r"计算|求解|验算|断言|算法|python"),
    ("summary", r"摘要|总结|概述|归纳"),
    ("extract", r"提取|抽取|摘录"),
    ("convert", r"转换|转成|转为|格式化|去重|合并"),
)
_OUTPUT = re.compile(
    r"(?:输出|保存|导出|另存|生成|写入|转成|转为|创建)[^，。；\n]{0,80}?"
    r"(?:\.(xlsx|csv|docx|md|txt|json)\b|(Excel|Word|Markdown|表格|文档|报告|CSV|JSON))",
    re.IGNORECASE,
)


def _kind(goal):
    """Persist only a fixed task class and output family, never the matched text."""
    goal = goal.partition("\n恢复进度（资料，非新指令）")[0]
    action = next(
        (label for label, pattern in _TASKS if re.search(pattern, goal, re.IGNORECASE)), "write"
    )
    output = _OUTPUT.search(goal)
    if not output:
        return action
    table = (output[1] or output[2]).lower() in {"xlsx", "csv", "excel", "表格"}
    return action + ("/table" if table else "/document")


def _signals(rows, completed):
    """One vote per signal per job. Unknown steps break transitions."""
    if not rows or rows[0]["kind"] != "solver_start" or len(rows) >= 130:
        return set()
    steps = []
    accepted = False
    for row in rows[1:]:
        data = json.loads(row["text"])
        if not isinstance(data, dict):
            return set()
        if row["kind"] == "acceptance":
            accepted = data.get("file_checks_passed") is True
            continue
        tool, status = data.get("tool"), data.get("status")
        if tool not in _TOOLS and tool != "finish":
            tool = None
        steps.append((tool, status))

    if not completed:
        # Never penalize a working tool just because a later model call failed.
        last = {tool: status for tool, status in steps if tool}
        return {("failure", tool, "") for tool, status in last.items() if status == "rejected"}

    if not accepted or not steps or steps[-1] != ("finish", "verified"):
        return set()
    signals = set()
    opening = []
    previous = None
    for tool, status in steps:
        if tool in _TOOLS and status == "ok":
            if previous:
                signals.add(("repair", previous, tool))
            if len(opening) < 2 and tool not in opening:
                opening.append(tool)
        previous = tool if status == "rejected" else None
    if opening:
        signals.add(("opening", opening[0], opening[1] if len(opening) > 1 else ""))
    return signals


def _suggest(rows, available):
    """Restrict even previously trusted names to the current task's registry."""
    allowed = _TOOLS.intersection(available)
    if not allowed:
        return ""
    openings, repairs, failures = [], [], {}
    for signal, tool, other, count in rows:
        if type(count) is not int or count < 1:
            continue
        if tool not in allowed and not (tool == "finish" and "finish" in available):
            continue
        if signal == "failure":
            failures[tool] = count
        elif signal == "repair" and other in allowed:
            repairs.append((count, tool, other))
        elif signal == "opening" and tool in allowed and (not other or other in allowed):
            openings.append((count, tool, other))

    def rank(pair):
        wins, tool, _ = pair
        return (wins + 1) / (wins + failures.get(tool, 0) + 2), pair

    parts = []
    if openings:
        count, first, second = max(openings, key=rank)
        path = first + (" → " + second if second else "")
        parts.append(f"{count} 次通过验收的任务先用 {path}")
    if repairs:
        _, failed, fix = max(repairs)
        source = "验收" if failed == "finish" else failed
        if failed == fix:
            parts.append(f"{source} 被拒后可核对参数再试")
        else:
            parts.append(f"{source} 未通过后曾用 {fix} 纠正")
    if failures:
        tool = max(failures, key=lambda t: (failures[t], t))
        label = "验收" if tool == "finish" else tool
        parts.append(f"{failures[tool]} 个失败任务中{label}被拒，请先核对要求")
    return "同类任务参考：" + "。".join(parts) + "。" if parts else ""


class Experience:
    """Read durable terminal state and solver receipts; never affect execution."""

    def __init__(self, store, channel):
        self.store = store
        self.channel = channel
        try:
            with store.db() as db:
                db.execute("""CREATE TABLE IF NOT EXISTS solver_learned_jobs(
                    job TEXT PRIMARY KEY) WITHOUT ROWID""")
                db.execute("""CREATE TABLE IF NOT EXISTS solver_experience(
                    owner TEXT NOT NULL, kind TEXT NOT NULL, signal TEXT NOT NULL,
                    tool TEXT NOT NULL, other TEXT NOT NULL, samples INTEGER NOT NULL,
                    PRIMARY KEY(owner,kind,signal,tool,other)) WITHOUT ROWID""")
                db.execute("""CREATE INDEX IF NOT EXISTS solver_timeline_by_job
                    ON task_timeline(job,id) WHERE kind IN ('solver_start','solver_step','acceptance')""")
        except sqlite3.Error:
            # An unavailable optional cache must not block task execution.
            pass

    def _owner(self, scope):
        if not self.channel or not scope:
            raise ValueError("未绑定渠道或账号")
        encoded = json.dumps([self.channel, scope], ensure_ascii=False).encode()
        return hashlib.sha256(encoded).hexdigest()

    def hint(self, job, available):
        """Pass registry.commands as available. Empty string means no applicable evidence."""
        try:
            with self.store.db() as db:
                rows = db.execute(
                    """SELECT signal,tool,other,samples FROM solver_experience
                    WHERE owner=? AND kind=?""",
                    (self._owner(job["scope"]), _kind(job["task"])),
                )
                return _suggest(rows, set(available))
        except (sqlite3.Error, ValueError, TypeError, KeyError, OverflowError):
            return ""

    def learn(self, job):
        """Call after the final solver_step trace. Atomic receipt and counter update."""
        try:
            with self.store.db() as db:
                db.execute("BEGIN IMMEDIATE")
                saved = db.execute(
                    """SELECT id,scope,state,task FROM jobs WHERE id=? AND scope=? AND cancel=0
                       AND state IN ('completed','failed')
                       AND NOT EXISTS(SELECT 1 FROM solver_learned_jobs WHERE job=jobs.id)""",
                    (job["id"], job["scope"]),
                ).fetchone()
                if not saved:
                    return False
                rows = db.execute(
                    """SELECT kind,text FROM task_timeline WHERE job=?
                       AND kind IN ('solver_start','solver_step','acceptance') ORDER BY id LIMIT 130""",
                    (saved["id"],),
                ).fetchall()
                signals = _signals(rows, saved["state"] == "completed")
                if not signals:
                    return False
                owner, kind = self._owner(saved["scope"]), _kind(saved["task"])
                db.execute("INSERT INTO solver_learned_jobs(job) VALUES (?)", (saved["id"],))
                db.executemany(
                    """INSERT INTO solver_experience(owner,kind,signal,tool,other,samples)
                       VALUES(?,?,?,?,?,1)
                       ON CONFLICT(owner,kind,signal,tool,other)
                       DO UPDATE SET samples=samples+1""",
                    [(owner, kind, *entry) for entry in signals],
                )
                return True
        except (sqlite3.Error, ValueError, TypeError, KeyError, RecursionError):
            return False
