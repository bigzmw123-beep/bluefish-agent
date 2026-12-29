"""Opt-in, paid acceptance run. Synthetic tasks, temporary store, no messaging account."""

import argparse
import asyncio
import json
from pathlib import Path
import tempfile
import tomllib

from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install
from bluefish_agent.task_context import save_input


class UnexpectedDesktop:
    async def run_job(self, job):
        raise AssertionError("unexpected DSH route")


async def check(config):
    providers = tomllib.loads(config.read_text("utf-8"))
    provider = next(item for item in providers["api_providers"] if item["name"] == "DeepSeek")
    model = next(
        item["model_identifier"]
        for item in providers["models"]
        if item.get("api_provider") == "DeepSeek" and "flash" in item.get("name", "")
    )
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = JobStore(root / "jobs")
        work = root / "workspaces"
        core = AssistantCore(store, Conversations(store, work))
        core.register("dsh_desktop", UnexpectedDesktop())
        router = install(core, work, provider, model, "local")
        if not router.solver.docker:
            raise ValueError("请先配置本机 Docker 镜像和 local 渠道")
        rows = []
        for index, (scope, data, expected) in enumerate(
            [
                ("fixture-A", [13, 80, 5, 19, 23], 19),
                ("fixture-A", [8, 6, 11, 12], 9.5),
                ("fixture-B", [-2, 5, 88, 7, 1], 5),
            ]
        ):
            item = save_input(store, scope, "samples.json", json.dumps(data).encode())
            goal = "【容器执行】读取 samples.json 中的数列，用 Python 标准库 statistics 计算中位数，写一条断言验证，生成 summary.json，仅含数值字段 median。请回读检查。"
            job = core.submit(scope, f"demo-{index}", goal, input_ids=[item["id"]])
            await core.run_once()
            final = store.get(job["id"], scope)
            with store.db() as db:
                events = [
                    json.loads(r[0])
                    for r in db.execute(
                        "SELECT text FROM task_timeline WHERE job=? AND kind='solver_step' ORDER BY id",
                        (job["id"],),
                    )
                ]
            record = {
                "case": index + 1,
                "state": final["state"],
                "tools": [r["tool"] for r in events],
                "experience": bool(events and events[0]["experience"]),
            }
            ok = final["state"] == "completed" and len(final["artifacts"]) == 1
            if ok:
                path = work / job["id"] / final["artifacts"][0]["relative_path"]
                ok = path.name == "summary.json" and json.loads(path.read_text("utf-8")) == {
                    "median": expected
                }
            ok = ok and any(r["tool"] == "docker_python" and r["status"] == "ok" for r in events)
            record["passed"] = ok and record["experience"] == (index == 1)
            rows.append(record)
            print(json.dumps(record), flush=True)
        if not all(row["passed"] for row in rows):
            raise SystemExit("acceptance failed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    asyncio.run(check(parser.parse_args().config))
