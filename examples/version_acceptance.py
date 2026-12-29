"""Paid synthetic acceptance for a new project, a compatible update and a restore."""

import argparse
import asyncio
import json
from pathlib import Path
import tomllib
import zipfile

from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install
from bluefish_agent.solver.project.testing import run

INITIAL = "开发一个三模块 Python 成绩分析工具。接收整数列表，返回含 count、sum、min、max 的 JSON 对象。空列表的 min 和 max 是 null，另外两项为0。把输入验证、统计、入口分开。"
CHANGE = '增加一种输入格式。若输入为对象 {"scores":[整数,...]}，只返回整数极差（最大值减最小值，空数组返回0）。原先直接传入列表时行为保持不变。保留现有模块。'


class NoDesktop:
    async def run_job(self, job):
        raise RuntimeError("unexpected desktop route")


def archive(root, key):
    with zipfile.ZipFile(root / "work" / key / "outputs" / "project.zip") as z:
        files = {
            n: z.read(n).decode()
            for n in z.namelist()
            if n.endswith(".py") and n not in ("cli.py", "test_project.py")
        }
        return files, json.loads(z.read("verification.json"))


async def demo(root, config):
    cfg = tomllib.loads(config.read_text("utf8"))
    provider = next(x for x in cfg["api_providers"] if x["name"] == "DeepSeek")
    model = next(
        x["model_identifier"]
        for x in cfg["models"]
        if x.get("api_provider") == "DeepSeek" and "flash" in x.get("name", "")
    )
    root.mkdir(parents=True, exist_ok=False)
    store = JobStore(root / "jobs")
    scope = "synthetic"

    async def submit(key, goal, parent=""):
        core = AssistantCore(store, Conversations(store, root / "work"))
        core.register("dsh_desktop", NoDesktop())
        router = install(core, root / "work", provider, model, "local")
        if not router.solver.docker:
            raise RuntimeError("需要已启用的本机容器")
        job = core.submit(scope, key, goal, parent_id=parent)
        if not await core.run_once():
            raise RuntimeError("执行位忙")
        result = store.get(job["id"], scope)
        if result["state"] != "completed":
            raise RuntimeError(result["error"])
        print(result["summary"], flush=True)
        return job["id"], router.solver.docker

    first, _ = await submit("v1", INITIAL)
    second, config_docker = await submit("v2", CHANGE, first)
    third, _ = await submit("v3", "【工程回滚 " + first + "】", second)
    original, v1 = archive(root, first)
    updated, v2 = archive(root, second)
    restored, v3 = archive(root, third)
    assert original == restored and v1["snapshot"] == v3["snapshot"]
    assert v2["version"]["parent"] == first and v2["version"]["changes"]
    assert v3["version"]["parent"] == second and v3["version"]["restored_from"] == first
    assert v2["passed"] > v1["passed"] and v2["holdout"] > v1["holdout"]
    probes = []
    for values in ([], [-8, 10, 4], [5, 5], [0], [123456, -9999]):
        probes.append(
            dict(input={"scores": values}, expected=max(values, default=0) - min(values, default=0))
        )
        probes.append(
            dict(
                input=values,
                expected=dict(
                    count=len(values),
                    sum=sum(values),
                    min=min(values, default=None),
                    max=max(values, default=None),
                ),
            )
        )
    extra = run(None, state={"files": updated, "cases": probes}, config=config_docker)
    assert extra["passed"] == len(probes)
    with store.db() as db:
        assert not db.execute("SELECT 1 FROM model_requests WHERE parent=?", (third,)).fetchone()
        assert db.execute("SELECT count(*) FROM events WHERE kind='file-0'").fetchone()[0] == 3
        packets = [
            json.loads(r[0])
            for r in db.execute(
                "SELECT text FROM task_timeline WHERE job=? AND kind='project_context' ORDER BY id",
                (second,),
            )
        ]
    result = dict(
        tests=[v["passed"] for v in (v1, v2, v3)],
        external_checks=extra["passed"],
        restored=True,
        restore_model_calls=0,
        source_context_bytes=packets,
    )
    (root / "report.json").write_text(json.dumps(result, indent=2), "utf8")
    print(result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(demo(args.root.resolve(), args.config))
