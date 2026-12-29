"""Opt-in paid, synthetic-only checks through the installed computer executor."""

import argparse
import asyncio
import json
import os
import time
import tomllib
from pathlib import Path
from unittest.mock import patch

from bluefish_agent.agent_core.checkpoints import Checkpoint
from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install
from bluefish_agent.task_context import save_input

TABLES = {
    "一月.csv": "地区,销售额,成本,备注\n华东,101,58,甲\n华南,200,120,乙\n华东,39,30,丙\n",
    "二月.csv": "区域,销售金额,成本,备注\n华南,60,20,丁\n",
}
DOCS = {
    "研发.txt": "发布检查表\n研发联调截止日期为3月12日。\n设备校验另行通知。",
    "测试.md": "# 测试安排\n回归测试截止日期为3月15日。\n说明会在茶水间举行。",
}
CASES = {
    "tables": (
        "请把两份表按地区分组汇总销售额，包含合计和平均值。输出 summary.json 和 report.md。",
        TABLES,
    ),
    "two_metrics": ("【自主协作】将两份表的销售额、成本分别跨表求和，输出 totals.json。", TABLES),
    "excerpts": (
        "请分别摘录两份资料中关于截止日期的原文，标明出处和行号，生成 quotes.json。",
        DOCS,
    ),
    "missing": ("【自主协作】请按地区汇总两份表中的退款金额，输出 refunds.json。", TABLES),
    "no_material": ("【自主协作】请按地区汇总销售额，输出 sales.json。", {}),
}


BATCH = {
    f"{team}.txt": f"交接记录 {index}\n{team}工作截止日期为4月{index + 10}日。\n周会安排在周五。"
    for index, team in enumerate(["开发", "测试", "设计", "运营", "验收"], 1)
}
CASES["batch"] = (
    "请分别摘录五份资料中关于截止日期的原文，标明出处和行号，输出 quotes.json。",
    BATCH,
)
CASES["bad_field"] = CASES["tables"]
CASES["wrong_metric"] = CASES["tables"]
CASES["large"] = (
    "【自主协作】按部门汇总五份表内的销售额和成本，分别输出每个指标的总和及均值，保存为 large.json。",
    {},
)
CASES["followup"] = ("【自主协作】将附件销售额按地区汇总，输出 summary.json 和 report.md。", {})


class NoDesktop:
    async def run_job(self, job):
        raise AssertionError("unexpected desktop delegation")


def validate(key, job, outputs):
    files = {item["name"] for item in job["artifacts"]}
    if key in {"missing", "no_material"}:
        return (
            job["state"] == "needs_clarification"
            and not files
            and ("补充" in job["error"] or "附上" in job["error"])
        )
    if job["state"] != "completed":
        return False

    def load(name):
        return json.loads((outputs / name).read_text("utf-8"))

    if key == "large":
        if files != {"large.json"}:
            return False
        data = load("large.json")["metrics"]
        expected = {"销售额": 250025000, "成本": 150000}
        return (
            len(data) == 2
            and {m["label"]: m["overall"]["sum"] for m in data} == expected
            and all(
                m["overall"]["count"] == 50000
                and m["overall"]["mean"] == expected[m["label"]] / 50000
                and len(m["groups"]) == 10
                and all(g["count"] == 5000 for g in m["groups"])
                for m in data
            )
        )
    if key in {"tables", "bad_field", "wrong_metric", "followup"}:
        if files != {"summary.json", "report.md"}:
            return False
        metric = load("summary.json")["metrics"][0]
        return (
            metric["overall"] == {"sum": 400, "mean": 100, "min": 39, "max": 200, "count": 4}
            and {g["group"]: (g["sum"], g["mean"]) for g in metric["groups"]}
            == {"华东": (140, 70), "华南": (260, 130)}
            and "400" in (outputs / "report.md").read_text("utf-8")
        )
    if key == "two_metrics":
        return files == {"totals.json"} and {
            m["label"]: m["overall"]["sum"] for m in load("totals.json")["metrics"]
        } == {"销售额": 400, "成本": 228}
    if files != {"quotes.json"}:
        return False
    sources = load("quotes.json")["sources"]
    documents = CASES[key][1]
    return (
        len(sources) == len(documents)
        and {s["name"] for s in sources} == documents.keys()
        and all(
            any(
                item["line"] == 2
                and item["quote"] in documents[s["name"]]
                and documents[s["name"]].splitlines()[1].split("为")[1][:-1] in item["quote"]
                for item in s["items"]
            )
            for s in sources
        )
    )


async def run(root, config, key, phase, width=3):
    cfg = tomllib.loads(config.read_text("utf-8"))
    provider = next(p for p in cfg["api_providers"] if p["name"] == "DeepSeek")
    model = next(
        m["model_identifier"]
        for m in cfg["models"]
        if m.get("api_provider") == "DeepSeek" and "flash" in m.get("name", "")
    )
    if phase != "resume":
        root.mkdir(parents=True, exist_ok=False)
    elif not (root / "jobs" / "jobs.sqlite3").is_file():
        raise ValueError("run --phase seed first")
    store = JobStore(root / "jobs")
    work = root / "work"
    core = AssistantCore(store, Conversations(store, work))
    core.register("dsh_desktop", NoDesktop())
    router = install(core, work, provider, model, "local")
    router.solver.branch_width = width
    injected = False
    if key in {"bad_field", "wrong_metric"}:
        choose = router.solver.choose

        async def inject(packet, schemas):
            nonlocal injected
            name, args = await choose(packet, schemas)
            if not injected and name == "plan_work" and args.get("metrics"):
                for binding in args["metrics"][0].get("bindings", []):
                    if binding.get("source") == "s2":
                        binding["column"] = "不存在的列" if key == "bad_field" else "成本"
                        injected = True
                        break
            return name, args

        router.solver.choose = inject
    goal, materials = CASES[key]
    if key == "large":
        materials = {
            f"月报{i}.csv": "部门,销售额,成本\n"
            + "".join(f"部门{n % 10},{n},{i}\n" for n in range(1, 10001))
            for i in range(1, 6)
        }
    if phase == "resume":
        if store.recover() != 1:
            raise AssertionError("no interrupted run")
        with store.db() as db:
            job_id = db.execute(
                "SELECT id FROM jobs WHERE scope='synthetic' AND request_key=?", (key,)
            ).fetchone()[0]
    else:
        ids = [
            save_input(store, "synthetic", name, text.encode())["id"]
            for name, text in materials.items()
        ]
        job = core.submit("synthetic", key, goal, input_ids=ids)
        job_id = job["id"]
        if job_id != core.submit("synthetic", key, goal, input_ids=ids)["id"]:
            raise AssertionError("duplicate request")
    start = time.perf_counter()
    if phase == "seed":
        original = Checkpoint.save

        def crash(instance, state, busy=False):
            original(instance, state, busy=busy)
            if instance.engine == "collaboration" and not busy and state["stage"] == "review":
                os._exit(73)  # test process only, after durable local evidence and before review

        with patch.object(Checkpoint, "save", crash):
            await core.run_once()
        raise AssertionError("review checkpoint not reached")
    await core.run_once()
    if key == "followup":
        if store.get(job_id, "synthetic")["state"] != "needs_clarification":
            raise AssertionError("empty inputs must pause")
        supplemental = [
            save_input(store, "synthetic", name, text.encode())["id"]
            for name, text in TABLES.items()
        ]
        job_id = core.submit(
            "synthetic",
            key + "-reply",
            "材料已补齐，继续汇总",
            input_ids=supplemental,
            parent_id=job_id,
        )["id"]
        await core.run_once()
    elapsed = round(time.perf_counter() - start, 3)
    final = store.get(job_id, "synthetic")
    valid = validate(key, final, work / job_id / "outputs")
    with store.db() as db:
        calls = db.execute(
            "SELECT agent,state,total_tokens FROM model_requests WHERE parent=? ORDER BY started",
            (job_id,),
        ).fetchall()
        events = db.execute(
            "SELECT count(*) FROM events WHERE job=? AND kind LIKE 'file-%'", (job_id,)
        ).fetchone()[0]
        nodes = (
            db.execute(
                "SELECT role,started,finished FROM plan_nodes WHERE job=? AND role IN ('statistics','extractor')",
                (job_id,),
            ).fetchall()
            if calls
            else []
        )
        checkpoint = db.execute(
            "SELECT data FROM collaboration_runs WHERE job=?", (job_id,)
        ).fetchone()
        routed = db.execute(
            "SELECT text FROM task_timeline WHERE job=? AND kind='executor_route'", (job_id,)
        ).fetchall()
        failed = db.execute(
            "SELECT text FROM task_timeline WHERE job=? AND kind='solver_failure'", (job_id,)
        ).fetchone()
    state = json.loads(checkpoint[0]) if checkpoint else {}
    overlap = any(a[1] < b[2] and b[1] < a[2] for i, a in enumerate(nodes) for b in nodes[i + 1 :])
    ok = (
        valid
        and events == len(final["artifacts"])
        and bool(routed)
        and all(r[0].startswith("collaboration ") for r in routed)
    )
    if phase == "resume":
        ok = ok and sum(c[0] == "coordinator" for c in calls) == 1 and len(nodes) == len(materials)
    if key in {"bad_field", "wrong_metric"}:
        ok = ok and injected and state.get("reused", 0) >= 1 and state.get("runs", 0) >= 2
    result = {
        "case": key,
        "injected": injected,
        "width": width,
        "reused": state.get("reused", 0),
        "phase": phase,
        "model": model,
        "ok": ok,
        "state": final["state"],
        "seconds": elapsed,
        "rounds": state.get("runs", 0),
        "file_events": events,
        "agent_calls": [c[0] for c in calls],
        "failed_calls": sum(c[1] != "completed" for c in calls),
        "tokens": sum(c[2] or 0 for c in calls),
        "unknown_usage": sum(c[2] is None for c in calls),
        "workers": len(nodes),
        "overlap": overlap,
        "category": json.loads(failed[0])["category"] if failed else "",
    }
    (root / "metrics.json").write_text(json.dumps(result, indent=2) + "\n", "utf-8")
    print(json.dumps(result), flush=True)
    return ok


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--case", choices=list(CASES), default="tables")
    parser.add_argument("--phase", choices=["run", "seed", "resume"], default="run")
    parser.add_argument("--width", type=int, choices=(1, 2, 3), default=3)
    args = parser.parse_args()
    if args.phase != "run" and args.case != "tables":
        parser.error("restart scenario uses the tables case")
    if not asyncio.run(run(args.root.resolve(), args.config, args.case, args.phase, args.width)):
        raise SystemExit(1)
