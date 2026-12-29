"""Paid synthetic acceptance for two Python projects and one headless desktop job."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import tomllib
import zipfile

from bluefish_agent.assistant import DshWorker, JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install
from bluefish_agent.solver.project.testing import run
from bluefish_agent.task_context import save_input

GOALS = [
    "开发三个模块的 Python 成绩分析工具。输入整数列表，返回含 count、sum、min、max 的 JSON 对象。空列表的 min 和 max 是 null，另外两项为0。把输入验证、统计、入口分开。",
    "写一个两模块 Python 去重工具。输入整数列表，返回按首次出现顺序去重后的整数列表，空列表返回空列表。",
]
PROBES = [[], [-10, 1, 2, 3], [5, 5], [0], [999, 0, -999, 999]]


def verify_archive(path, index, config):
    with zipfile.ZipFile(path) as z:
        files = {
            name: z.read(name).decode()
            for name in z.namelist()
            if name.endswith(".py") and name not in ("cli.py", "test_project.py")
        }
        report = json.loads(z.read("verification.json"))
    assert len(files) == 3 - index and report["holdout"] >= 3
    cases = []
    for values in PROBES:
        expected = (
            list(dict.fromkeys(values))
            if index
            else dict(
                count=len(values),
                sum=sum(values),
                min=min(values, default=None),
                max=max(values, default=None),
            )
        )
        cases.append({"input": values, "expected": expected})
    checks = run(None, state=dict(files=files, cases=cases), config=config)
    assert checks["passed"] == len(PROBES)
    return dict(
        modules=len(files), public=report["public"], blind=report["holdout"], extra=checks["passed"]
    )


async def demo(args):
    cfg = tomllib.loads(args.config.read_text("utf8"))
    provider = next(x for x in cfg["api_providers"] if x["name"] == "DeepSeek")
    model = next(
        x["model_identifier"]
        for x in cfg["models"]
        if x.get("api_provider") == "DeepSeek" and "flash" in x.get("name", "")
    )
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    work = root / "work"
    store = JobStore(root / "jobs")
    core = AssistantCore(store, Conversations(store, work))
    key = provider["api_key"]
    command = json.loads(args.app.read_text("utf8"))["command"]
    worker = DshWorker(
        store,
        command,
        lambda: dict(os.environ, ELECTRON_RUN_AS_NODE="1", DEEPSEEK_API_KEY=key),
        work,
        args.patch.resolve(),
        timeout=240,
        secrets=[key],
    )
    core.register("dsh_desktop", worker)
    router = install(core, work, provider, model, "local")
    if not router.solver.docker:
        raise RuntimeError("需要已启用的本机容器")
    jobs = [core.submit(f"synthetic-{i}", "task", goal) for i, goal in enumerate(GOALS)]
    item = save_input(store, "desktop", "sample.txt", b"7 11 17")
    jobs.append(
        core.submit(
            "desktop",
            "task",
            "【DSH】读取 sample.txt 中的三个整数，求和。仅交付 total.txt，文件只写结果数字。不要联网或安装软件。",
            input_ids=[item["id"]],
            acceptance=[{"file": "total.txt"}],
        )
    )
    await asyncio.gather(*(core.run_once() for _ in jobs))
    with store.db() as db:
        overlap = db.execute("SELECT min(finished)-max(started) FROM task_metrics").fetchone()[0]
        events = db.execute("SELECT count(*) FROM events WHERE kind='file-0'").fetchone()[0]
        routes = [
            db.execute(
                "SELECT text FROM task_timeline WHERE job=? AND kind='executor_route'", (job["id"],)
            )
            .fetchone()[0]
            .split()[0]
            for job in jobs
        ]
    print(
        "states",
        [store.get(j["id"], j["scope"])["state"] for j in jobs],
        "routes",
        routes,
        flush=True,
    )
    assert routes == ["project", "project", "dsh"] and overlap > 0 and events == 3
    for j in jobs:
        assert store.get(j["id"], j["scope"])["state"] == "completed"
    assert (work / jobs[-1]["id"] / "outputs" / "total.txt").read_text("utf-8-sig").strip() == "35"
    results = [
        verify_archive(work / job["id"] / "outputs" / "project.zip", i, router.solver.docker)
        for i, job in enumerate(jobs[:2])
    ]
    report = dict(
        routes=routes, overlap_seconds=round(overlap, 3), projects=results, file_events=events
    )
    (root / "report.json").write_text(json.dumps(report, indent=2), "utf8")
    print(report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("config", "app", "patch", "root"):
        parser.add_argument("--" + name, type=Path, required=True)
    asyncio.run(demo(parser.parse_args()))
