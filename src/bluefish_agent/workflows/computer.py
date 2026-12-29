"""Versioned, project-scoped computer workflow contracts. DSH remains an executor."""

import json, re, time
from pathlib import Path
from urllib.parse import urlparse
from ..task_context import context
from ..assistant import confined

CONTRACTS = {
    "research": {
        "name": "选题调研",
        "stages": ["明确问题", "收集证据", "比较与归纳", "形成结论"],
        "files": ["research.md", "sources.json"],
        "instructions": """先界定问题和默认范围，再检索并实际读取资料，比较方案后给结论。优先一手来源，区分事实、推断、未确定项。不能上网或缺少材料时明确报告，不假装检索。
research.md 包含问题、范围、对比、结论、限制，重要结论用 [S1] 等来源编号引用。
sources.json 格式 {"sources":[{"id":"S1","type":"web或file","locator":"实际读取的URL或输入文件路径","accessed_at":"读取时间","excerpt":"支持结论的短摘录","claims":["支持的具体结论"]}]}。仅记录实际读取的材料，不用搜索摘要冒充全文。不要为了凑数量编来源。""",
    },
    "design": {
        "name": "项目详细设计",
        "stages": ["核对现状与需求", "比较并确定方案", "模块与接口设计", "拆解验收任务"],
        "files": ["design.md", "tasks.json"],
        "instructions": """先读取明确提供的项目代码与资料，区分现状、建议和假设。没有仓库时可做概念设计，但说明尚未核对代码；依赖关键缺失材料时报告partial。简单功能不膨胀成大系统。
design.md 包含目标与非目标、现状依据、方案取舍、模块职责、数据与接口、错误处理、兼容迁移、验收标准。
tasks.json 格式 {"tasks":[{"id":"T1","title":"可独立验收的增量","depends":[],"requirements":["对应需求"],"acceptance":["可观察的验收条件"]}]}。依赖仅引用前序任务；不能用“代码写完”冒充业务验收。""",
    },
    "implementation": {
        "name": "项目实现与验收",
        "stages": ["核对设计与本轮范围", "实现一个增量", "运行检查与修复", "交付与交接"],
        "files": ["delivery.md", "acceptance.json"],
        "instructions": """先读取引用的设计、任务和当前代码，确定本轮最小可验收增量，再修改、实际检查、修复。只在授权工作区执行，不修改未授权原仓库，不推送或部署。没有代码或无法定位明确任务时报告缺失，不能用说明文件冒充实现。
delivery.md 记录实际变更、已完成与未完成、检查结果和下一步，交付本轮实际代码文件。
acceptance.json 格式 {"implemented_files":["本轮outputs目录内相对路径"],"checks":[{"requirement":"验收要求","command":"实际运行的命令","expected_exit_code":0,"exit_code":0,"passed":true,"evidence_file":"本轮outputs内检查日志路径"}],"remaining":[]}。expected_exit_code必须按验收要求事先声明；错误路径通常预期非零，不能把预期的失败退出当作验收失败。技术检查与业务验收分别列出；不可运行的检查明确写失败或未完成，不能自报通过。日志中不包含凭据。""",
    },
}


def detect(text, parent_kind=""):
    from ..task_lifecycle import directive

    text = directive(text)["text"]
    if "【仓库修复】" in text:
        return ""
    text = re.sub(
        r"(?:不要|不用|无需|禁止|不)(?:编写|写|修改|开发|实现)(?:任何)?(?:代码|脚本|软件|功能)[^，。；\n]*",
        "",
        text,
    )
    # Negative requests must not become execution workflows.
    if re.search(r"只(?:需|要)?(?:回答|解释)|不用(?:执行|修改)|不要(?:执行|修改)", text):
        return ""
    for marker, kind in (
        ("调研", "research"),
        ("详细设计", "design"),
        ("项目推进", "implementation"),
    ):
        if "【" + marker + "工作流】" in text:
            return kind
    text = re.split(r"[：:\n]", text, maxsplit=1)[0]
    if re.search(r"^(?:请|帮我|给我)?(?:调研|研究一下)|【调研工作流】", text):
        return "research"
    if re.search(
        r"(?:按|根据|基于).{0,30}(?:实现|开发|编写代码)|^(?:请|帮我|给我)?(?:实现|开发|编写代码)|项目推进|继续推进",
        text,
    ):
        return "implementation"
    if re.search(r"详细设计|技术设计|设计方案|设计一下|做.{0,6}设计|出.{0,6}设计", text):
        return "design"
    if re.search(r"调研|资料整理|研究一下|research\b", text, re.I):
        return "research"
    if re.search(
        r"实现|编写代码|写代码|开发|项目推进|继续推进|按.{0,12}(?:方案|设计).{0,8}(?:做|推进)", text
    ):
        return "implementation"
    if parent_kind and re.search(r"继续|修改|完善|补充|改一下|优化", text):
        return parent_kind
    return ""


class Workflows:
    def __init__(self, store):
        self.store = store
        with store.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS workflow_runs(job TEXT PRIMARY KEY,scope TEXT NOT NULL,project TEXT NOT NULL,kind TEXT NOT NULL,version INTEGER NOT NULL,state TEXT NOT NULL,data TEXT NOT NULL,updated REAL NOT NULL)"
            )
        # Host recovery has already fenced unknown tasks; never replay their work.
        with store.db() as db:
            db.execute(
                "UPDATE workflow_runs SET state=(SELECT CASE WHEN j.state='completed' THEN 'needs_review' ELSE j.state END FROM jobs j WHERE j.id=workflow_runs.job),updated=? WHERE state='running' AND job IN (SELECT id FROM jobs WHERE state IN ('completed','partial','failed','cancelled','interrupted','handed_off'))",
                (time.time(),),
            )

    def get(self, job, scope):
        with self.store.db() as db:
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE job=? AND scope=?", (job, scope)
            ).fetchone()
        if not row:
            return None
        value = dict(row)
        value["data"] = json.loads(value["data"])
        return value

    def prepare(self, job):
        previous = self.get(job["id"], job["scope"])
        if previous:
            return previous
        spec = context(self.store, job["id"])
        parent = self.get(spec.get("parent_id", ""), job["scope"])
        kind = spec.get("workflow_kind") or (
            parent["kind"]
            if parent and spec.get("context_mode") == "redo"
            else detect(job["task"], parent["kind"] if parent else "")
        )
        if kind and kind not in CONTRACTS:
            raise ValueError("unsupported workflow")
        if not kind:
            return None
        contract = CONTRACTS[kind]
        data = {
            "parent_job": spec.get("parent_id", ""),
            "contract": contract,
            "stages": [{"name": n, "state": "pending"} for n in contract["stages"]],
            "checks": [],
            "evidence_level": "contract_checks_not_independent_semantic_verification",
        }
        with self.store.db() as db:
            db.execute(
                "INSERT OR IGNORE INTO workflow_runs VALUES(?,?,?,?,?,?,?,?)",
                (
                    job["id"],
                    job["scope"],
                    spec.get("project_id", ""),
                    kind,
                    1,
                    "running",
                    json.dumps(data, ensure_ascii=False),
                    time.time(),
                ),
            )
        self.store.trace(job["id"], "workflow", "工作流：" + contract["name"] + "；版本1")
        return self.get(job["id"], job["scope"])

    def prompt(self, run):
        if not run:
            return ""
        c = run["data"].get("contract", CONTRACTS[run["kind"]])
        return (
            "\n【工作流契约 v1："
            + c["name"]
            + "】\n阶段："
            + " → ".join(c["stages"])
            + "\n"
            + c["instructions"]
            + "\n用户指定的其他交付物仍须满足；标准文件均放本轮outputs目录，不改变原始授权范围。临时测试输入不要放outputs，outputs只保留必要交付文件，最多20份；检查日志尽量汇总到verification.log。"
        )

    def evaluate(self, run, output):
        if not run:
            return []
        output = Path(output)
        c = run["data"].get("contract", CONTRACTS[run["kind"]])
        checks = []

        def check(name, passed):
            checks.append({"name": name, "passed": bool(passed)})

        def read(name):
            p = confined(output, output / name)
            if p.stat().st_size > 500000:
                raise ValueError("workflow evidence too large")
            return p.read_text("utf-8-sig")

        try:
            for name in c["files"]:
                check("file:" + name, bool(read(name).strip()))
            if run["kind"] == "research":
                report = read("research.md")
                sources = json.loads(read("sources.json"))["sources"]
                check("nonempty_sources", isinstance(sources, list) and 0 < len(sources) <= 50)
                seen = set()
                for source in sources:
                    sid = source["id"]
                    locator = source["locator"]
                    parsed = urlparse(locator)
                    check(
                        "source:" + str(sid),
                        bool(re.fullmatch(r"S\d+", sid))
                        and sid not in seen
                        and "[" + sid + "]" in report
                        and bool(source["excerpt"].strip())
                        and bool(source["accessed_at"])
                        and isinstance(source["claims"], list)
                        and bool(source["claims"])
                        and (
                            source["type"] == "file"
                            or source["type"] == "web"
                            and parsed.scheme in ("http", "https")
                            and bool(parsed.netloc)
                        ),
                    )
                    seen.add(sid)
            elif run["kind"] == "design":
                tasks = json.loads(read("tasks.json"))["tasks"]
                seen = set()
                check("nonempty_tasks", isinstance(tasks, list) and 0 < len(tasks) <= 50)
                for task in tasks:
                    check(
                        "task:" + str(task["id"]),
                        isinstance(task["id"], str)
                        and task["id"] not in seen
                        and bool(task["title"])
                        and isinstance(task["depends"], list)
                        and all(d in seen for d in task["depends"])
                        and isinstance(task["requirements"], list)
                        and bool(task["requirements"])
                        and isinstance(task["acceptance"], list)
                        and bool(task["acceptance"]),
                    )
                    seen.add(task["id"])
            else:
                evidence = json.loads(read("acceptance.json"))
                files = evidence["implemented_files"]
                tests = evidence["checks"]
                check(
                    "actual_code_delivery",
                    isinstance(files, list)
                    and bool(files)
                    and all(
                        f not in c["files"] and f != "result.json" and bool(read(f).strip())
                        for f in files
                    )
                    and any(
                        Path(f).suffix.lower()
                        in (
                            ".py",
                            ".js",
                            ".mjs",
                            ".ts",
                            ".tsx",
                            ".jsx",
                            ".html",
                            ".css",
                            ".sql",
                            ".go",
                            ".rs",
                            ".java",
                            ".cs",
                            ".cpp",
                            ".c",
                            ".sh",
                            ".ps1",
                        )
                        for f in files
                    ),
                )
                check("checks_present", isinstance(tests, list) and bool(tests))
                for i, t in enumerate(tests):
                    check(
                        "executor_check:" + str(i),
                        bool(t["requirement"])
                        and bool(t["command"])
                        and type(t["exit_code"]) is int
                        and type(t.get("expected_exit_code", 0)) is int
                        and t["exit_code"] == t.get("expected_exit_code", 0)
                        and t["passed"] is True
                        and bool(read(t["evidence_file"]).strip()),
                    )
                check("no_remaining", evidence["remaining"] == [])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            check("valid_evidence_schema", False)
        return checks

    def finish(self, job, output):
        run = self.get(job["id"], job["scope"])
        if not run:
            return None
        checks = self.evaluate(run, output)
        final = self.store.get(job["id"], job["scope"])
        passed = bool(checks) and all(c["passed"] for c in checks) and final["state"] == "completed"
        data = run["data"]
        data["checks"] = checks
        data["stages"] = [
            {"name": s["name"], "state": "contract_passed" if passed else "unverified"}
            for s in data["stages"]
        ]
        data["runtime_state"] = final["state"]
        data["files"] = [{"name": a["name"], "sha256": a["sha256"]} for a in final["artifacts"]]
        state = (
            "contract_passed"
            if passed
            else final["state"]
            if final["state"] != "completed"
            else "needs_review"
        )
        with self.store.db() as db:
            db.execute(
                "UPDATE workflow_runs SET state=?,data=?,updated=? WHERE job=?",
                (state, json.dumps(data, ensure_ascii=False), time.time(), job["id"]),
            )
        self.store.trace(
            job["id"],
            "workflow_acceptance",
            json.dumps({"state": state, "checks": checks}, ensure_ascii=False),
        )
        return self.get(job["id"], job["scope"])
