"""Local read models. No tool inputs, message bodies, results or credentials go to the webview."""

import hashlib
import json
import re
import sqlite3
from contextlib import closing, contextmanager

from ..solver.project.checkpoint import unpack
from ..solver.project.testing import fingerprint


@contextmanager
def connect(path):
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=0.35)
    ) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def tables(db):
    return {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def safe(text):
    text = re.sub(
        r"(?i)https?://\S+|(?:[A-Z]:[\\/]|/home/|/Users/)\S+|\S+@\S+|\b(?:sk-|cli_|ou_|oc_)\S+|[a-zA-Z0-9_-]{22,}|\d{7,}",
        "[已隐藏]",
        str(text),
    )
    return re.sub(
        r"(?i)(?:密钥|密码|token|secret|api.?key|password).*$", "[已隐藏]", text.replace("\n", " ")
    )[:72]


def opaque(account, task):
    return hashlib.sha256(json.dumps([account, task]).encode()).hexdigest()[:16]


def usage(db, channel, inbox):
    key = "account,parent" if inbox else "principal,parent"
    sql = f"""SELECT {key},count(*),sum(total_tokens),sum(total_tokens IS NULL),
        sum(duration_ms),sum(state='failed') FROM model_requests WHERE channel=? {" " if inbox else "AND account=principal"} GROUP BY {key}"""
    return {
        (r[0], r[1]): dict(calls=r[2], tokens=r[3], unknown=r[4], ms=r[5], failures=r[6])
        for r in db.execute(sql, (channel,))
    }


def issue(error):
    for pattern, msg in [
        ("超时|时限|Timeout", "超过执行时限"),
        ("重启|中断|进程关闭", "执行中断，需核对原任务"),
        ("权限|拒绝|授权", "权限不足或需要授权"),
        ("验收|测试|检查失败", "未通过验收"),
        ("容器|Docker", "容器不可用或运行失败"),
        ("模型|预算", "模型请求失败或预算耗尽"),
        ("文件|附件|交付", "文件或交付异常"),
        ("未完成|限制", "未完成全部要求"),
    ]:
        if re.search(pattern, error or ""):
            return msg
    return ""


def listing(db, channel, inbox, reveal):
    names = tables(db)
    stats = usage(db, channel, inbox) if "model_requests" in names else {}
    items = []
    if inbox:
        for r in db.execute("SELECT * FROM agent_plans ORDER BY rowid DESC LIMIT 300"):
            d = json.loads(r["data"])
            code = opaque(r["account"], r["task"])
            start = d.get("created", 0)
            items.append(
                dict(
                    id=code,
                    name=safe(d.get("goal", "")) if reveal else "协作任务",
                    state=r["state"],
                    start=start,
                    end=d.get("advanced_at"),
                    tools=None,
                    usage=stats.get((r["account"], r["task"])),
                )
            )
        return items
    versions = {}
    if "project_runs" in names:
        versions = {
            r[0]: (r[1], r[2])
            for r in db.execute(
                """SELECT job, json_extract(data,'$.version.number'),json_extract(data,'$.stage')
            FROM project_runs WHERE channel=? AND json_valid(data)""",
                (channel,),
            )
        }
    for r in db.execute("""SELECT j.id,j.title,j.scope,j.created,j.state,j.updated,j.error,m.started,m.finished,m.tool_calls
       FROM jobs j LEFT JOIN task_metrics m ON m.job=j.id LEFT JOIN task_context c ON c.job=j.id
       WHERE coalesce(json_extract(c.data,'$.kind'),'task')<>'chat'
       ORDER BY j.created DESC LIMIT 300"""):
        code = r["id"]
        ver, stage = versions.get(code, (None, None))
        items.append(
            dict(
                id=code,
                name=safe(r["title"]) if reveal else ("工程任务" if stage else "电脑任务"),
                state=r["state"],
                start=r["started"] or r["created"],
                end=r["finished"] or r["updated"],
                reason="等待请求人补充资料或确认字段"
                if r["state"] == "needs_clarification"
                else issue(r["error"]),
                tools=r["tool_calls"] if r["started"] else None,
                usage=stats.get((r["scope"], code)),
                version=ver,
                stage=stage,
            )
        )
    return items


def version(db, channel, key, scope=None):
    row = db.execute(
        """SELECT r.* FROM project_runs r JOIN jobs j ON r.job=j.id AND r.scope=j.scope
                 WHERE j.state='completed' AND r.job=? AND r.channel=? AND r.busy=0""",
        (key, channel),
    ).fetchone()
    if not row:
        raise ValueError("不可用版本")
    state = unpack(row, scope or row["scope"], channel)
    if state.get("stage") != "verified" or state.get("verified") != fingerprint(state):
        raise ValueError("版本校验失败")
    return row["scope"], state


def timeline(db, key):
    events = []
    for r in db.execute(
        "SELECT kind,text,created FROM task_timeline WHERE job=? ORDER BY id DESC LIMIT 200", (key,)
    ):
        kind = r["kind"]
        if kind not in {
            "acceptance",
            "agent_loop",
            "collaboration_checkpoint",
            "job_recovery",
            "repository_checkpoint",
            "repository_baseline",
            "repository_index",
            "repository_test",
            "project_failure",
            "project_replan",
            "project_retry",
            "executor_route",
            "planning_fallback",
            "planning",
            "solver_failure",
            "project_checkpoint",
            "solver_step",
            "project_verified",
            "scheduler",
            "workflow_acceptance",
            "workflow",
            "completion_error",
            "tool",
            "acceptance-correction",
        }:
            continue
        try:
            d = json.loads(r["text"])
        except ValueError:
            d = {}
        if not isinstance(d, dict):
            d = {}
        tag = d.get("category") or d.get("stage") or d.get("phase") or ""
        if kind == "project_replan":
            tag = d.get("strategy", "")
        if kind == "executor_route":
            tag = r["text"].split(" ")[0]
        if not re.fullmatch("[a-z_]{0,32}", str(tag)):
            tag = ""
        events.append(
            dict(
                kind=kind,
                tag=tag,
                at=r["created"],
                ms=d.get("queue_ms", d.get("ms")),
                count=d.get("tests", d.get("passed", d.get("selected"))),
                bad=(kind == "repository_test" and bool(d.get("failed")))
                or d.get("status") == "rejected"
                or d.get("file_checks_passed") is False,
            )
        )
    return events


def graph(db, channel, scope, key, reveal=False):
    result = []
    seen = {}
    plan = None
    goals = {}
    for row in db.execute(
        """SELECT node,role,deps,state,started,finished,CASE WHEN role='plan' THEN result END AS plan FROM plan_nodes
        WHERE channel=? AND scope=? AND job=? ORDER BY started,rowid""",
        (channel, scope, key),
    ):
        parents = [seen[k] for k in json.loads(row["deps"]) if k in seen]
        if not parents and plan is not None and row["role"] not in ("plan", "coordinator"):
            parents = [plan]
        idx = len(result)
        if row["role"] in ("plan", "coordinator"):
            plan = idx
            if reveal and row["plan"]:
                goals = {
                    item["id"]: safe(item["goal"])
                    for item in json.loads(row["plan"])
                    if isinstance(item, dict) and "goal" in item and "id" in item
                }
        seen[row["node"]] = idx
        result.append(
            dict(
                id=idx,
                subject=goals.get(row["node"], ""),
                role=row["role"],
                deps=parents,
                state=row["state"],
                start=row["started"],
                end=row["finished"],
            )
        )
    return result


def collaboration(db, channel, scope, key, nodes):
    """Only aggregate counters. Never return plans, file names, extracted text or cell values."""
    row = db.execute(
        """SELECT json_extract(data,'$.runs'),json_extract(data,'$.executed'),
                  json_extract(data,'$.reused')
           FROM collaboration_runs WHERE channel=? AND scope=? AND job=? AND json_valid(data)""",
        (channel, scope, key),
    ).fetchone()
    if not row or not all(type(n) is int and n >= 0 for n in row):
        return None
    times = []
    for n in nodes:
        if n["role"] in {"statistics", "extractor"} and n["end"] and n["end"] > n["start"]:
            times.extend([(n["start"], 1), (n["end"], -1)])
    peak = active = 0
    for _, delta in sorted(times):
        active += delta
        peak = max(peak, active)
    return {"rounds": row[0], "executed": row[1], "reused": row[2], "peak": peak}


def detail(db, channel, inbox, key, reveal=False):
    names = tables(db)
    data = dict(events=[], nodes=[], calls=[], versions=[], team=[])
    if inbox:
        account, ref = next(
            (r[0], r[1])
            for r in db.execute("SELECT account,task FROM agent_plans")
            if opaque(*r) == key
        )
        if "specialist_tasks" in names:
            data["team"] = [
                dict(r)
                for r in db.execute(
                    """SELECT agent,state,model_calls,created,updated FROM specialist_tasks
                    WHERE account=? AND parent=? AND channel=? ORDER BY created""",
                    (account, ref, channel),
                )
            ]
        if "executions" in names:
            row = db.execute(
                "SELECT job FROM executions WHERE account=? AND task=?", (account, ref)
            ).fetchone()
            if row:
                data["linked"] = row[0]
        condition = "account=?"
    else:
        job = db.execute("SELECT scope,state FROM jobs WHERE id=?", (key,)).fetchone()
        if not job:
            raise ValueError()
        account = job["scope"]
        ref = key
        condition = "principal=? AND account=principal"
        data["events"] = timeline(db, key)
        if "plan_nodes" in names:
            data["nodes"] = graph(db, channel, account, key, reveal)
        if "collaboration_runs" in names:
            data["collaboration"] = collaboration(db, channel, account, key, data["nodes"])
        if (
            "project_runs" in names
            and job["state"] == "completed"
            and db.execute(
                "SELECT 1 FROM project_runs WHERE job=? AND channel=?", (key, channel)
            ).fetchone()
        ):
            cursor = key
            while cursor and len(data["versions"]) < 25:
                _, state = version(db, channel, cursor, account)
                v = state.get("version", {})
                data["versions"].append(
                    dict(
                        id=cursor,
                        number=v.get("number", 1),
                        commit=v.get("commit", "")[:9],
                        changes=v.get("changes", []),
                        passed=state["passed"],
                        hidden=len(state.get("holdout", [])),
                        restored=bool(state.get("restore")),
                    )
                )
                cursor = v.get("parent")
    if "model_requests" in names:
        data["calls"] = [
            dict(r)
            for r in db.execute(
                f"""SELECT agent,state,started,duration_ms,total_tokens,
             prompt_tokens,completion_tokens,cached_tokens,error_type FROM model_requests
             WHERE channel=? AND {condition} AND parent=? ORDER BY started DESC LIMIT 100""",
                (channel, account, ref),
            )
        ]
    return data
