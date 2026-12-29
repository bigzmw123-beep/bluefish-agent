"""Paid synthetic project run. Pass --seed once and --resume in a new process."""

import argparse
import asyncio
import json
from pathlib import Path
import tomllib
from unittest.mock import patch
import zipfile

from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install
from bluefish_agent.solver.project.checkpoint import Journal
from bluefish_agent.solver.project.testing import run
from bluefish_agent.task_context import save_input

GOAL = "【工程执行】修复两模块订单计价工程，保留原有两个文件，不加模块。输入是以分计的非负整数价格列表，满10000打九折，结果向下取整。返回整数总价。"
SOURCES = {
    "main.py": "from pricing import price\n\ndef solve(data):\n    return price(sum(data))\n",
    "pricing.py": "def price(amount):\n    return amount * 9 // 10 if amount > 10000 else amount\n",
}
CASES = [
    dict(input=x, expected=y)
    for x, y in [
        ([], 0),
        ([9999], 9999),
        ([7000, 3000], 9000),
        ([10001], 9000),
        ([9000, 6000], 13500),
    ]
]
HOLDOUT = [
    dict(input=x, expected=y)
    for x, y in [([10000], 9000), ([2599, 3601, 3800], 9000), ([10999], 9899), ([123, 456], 579)]
]


class Restart(BaseException):
    """Simulate worker loss immediately after committing the repair checkpoint."""


class NoDesktop:
    async def run_job(self, job):
        raise AssertionError("unexpected desktop route")


async def demo(root, config, seed):
    cfg = tomllib.loads(config.read_text("utf-8"))
    provider = next(p for p in cfg["api_providers"] if p["name"] == "DeepSeek")
    model = next(
        m["model_identifier"]
        for m in cfg["models"]
        if m.get("api_provider") == "DeepSeek" and "flash" in m.get("name", "")
    )
    if seed:
        root.mkdir(parents=True, exist_ok=False)
    elif not (root / "jobs" / "jobs.sqlite3").is_file():
        raise ValueError("请先运行 --seed")
    store = JobStore(root / "jobs")
    work = root / "work"
    core = AssistantCore(store, Conversations(store, work))
    core.register("dsh_desktop", NoDesktop())
    router = install(core, work, provider, model, "local")
    scope = "synthetic-project"
    if seed:
        attachments = SOURCES | {"cases.json": json.dumps(CASES)}
        ids = [save_input(store, scope, k, v.encode())["id"] for k, v in attachments.items()]
        core.submit(scope, "bug", GOAL, input_ids=ids)
        job = store.claim()
        save = Journal.save

        def checkpoint(self, state, busy=False):
            save(self, state, busy)
            if not busy and state["stage"] == "repair":
                print("Saved after first test", state["passed"], "/", len(CASES), flush=True)
                raise Restart

        with patch.object(Journal, "save", checkpoint):
            try:
                await router.run_job(job)
            except Restart:
                return
        raise RuntimeError("未达到预期中断点 " + store.get(job["id"], scope)["error"])
    if len(store.list()) != 1 or store.list()[0]["scope"] != scope:
        raise RuntimeError("仅允许独立验收目录")
    if store.recover() != 1 or not await core.run_once():
        raise RuntimeError("检查点没有恢复")
    final = store.list()[0]
    if final["state"] != "completed":
        raise RuntimeError(final["error"])
    archive = work / final["id"] / "outputs" / "project.zip"
    with zipfile.ZipFile(archive) as z:
        files = {name: z.read(name).decode() for name in z.namelist() if name in SOURCES}
        assert json.loads(z.read("cases.json")) == CASES
        report = json.loads(z.read("verification.json"))
    check = run(None, state={"files": files, "cases": HOLDOUT}, config=router.solver.docker)
    with store.db() as db:
        stages = [
            json.loads(r[0])["stage"]
            for r in db.execute(
                "SELECT text FROM task_timeline WHERE kind='project_checkpoint' ORDER BY id"
            )
        ]
        receipts = db.execute("SELECT count(*) FROM events WHERE kind='file-0'").fetchone()[0]
    print(
        "Stages",
        stages,
        "tests",
        report["passed"],
        "extra",
        check["passed"],
        "file events",
        receipts,
    )
    assert (
        check["passed"] == len(HOLDOUT)
        and receipts == 1
        and stages[0:4] == ["review", "test", "replan", "repair"]
        and stages.count("replan") == stages.count("repair")
        and stages.count("test") == report["attempts"]
    )
    assert report["holdout"] >= 3 and report["passed"] == len(CASES) + report["holdout"]
    print(archive)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--seed", action="store_true")
    mode.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    asyncio.run(demo(args.root, args.config, args.seed))
