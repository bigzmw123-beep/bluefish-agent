"""Paid local repair of a real v0.20 regression plus a controlled second fault."""

import argparse
import asyncio
import hashlib
import json
import os
import time
import tomllib
import zipfile
from pathlib import Path

from bluefish_agent.agent_core.checkpoints import Checkpoint
from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.repository_delivery import Repositories
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install
from bluefish_agent.solver.repository.snapshot import git, read
from bluefish_agent.solver.repository.testing import run

BASE = "184cf59ad64f1b74cd4030277c87dde810121005"
ROOT = Path(__file__).resolve().parents[1]
TEST = "tests/test_solver_prompts.py"
SECOND = "tests/test_solver_planner.py"
REGISTRY = "src/bluefish_agent/solver/registry.py"


def seed(path):
    files = read(ROOT, BASE)
    files[TEST] = (ROOT / TEST).read_text("utf-8-sig")
    tag = 'omitted.add("read_file")'
    assert files[REGISTRY].count(tag) == 1
    files[REGISTRY] = files[REGISTRY].replace(tag, "pass")
    path.mkdir()
    git(path, "init", "--template=")
    for name, text in files.items():
        p = path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode())
    git(path, "add", ".")
    git(
        path,
        "-c",
        "user.name=BlueFish",
        "-c",
        "user.email=test@bluefish.invalid",
        "commit",
        "-qm",
        "offline fixture",
    )
    return files


def stop_after_candidate():
    # Test harness only. Simulate abrupt process loss after SQLite commits.
    save = Checkpoint.save

    def stop(journal, state, busy=False):
        save(journal, state, busy)
        if not busy and journal.engine == "repository" and state["stage"] == "test":
            print("Candidate saved, ending test process", flush=True)
            os._exit(73)

    Checkpoint.save = stop


async def main(root, config, phase="single"):
    source = root / "source"
    if phase == "resume":
        if not (root / "jobs/jobs.sqlite3").is_file():
            raise ValueError("缺少验收任务库")
        files = read(source, "HEAD")
    else:
        root.mkdir(parents=True, exist_ok=False)
        files = seed(source)
        if phase == "seed":
            stop_after_candidate()
    cfg = tomllib.loads(config.read_text("utf8"))
    provider = next(x for x in cfg["api_providers"] if x["name"] == "DeepSeek")
    model = next(
        x["model_identifier"]
        for x in cfg["models"]
        if x.get("api_provider") == "DeepSeek" and "flash" in x["name"]
    )
    store = JobStore(root / "jobs")
    work = root / "work"
    repos = Repositories(store, work)
    core = AssistantCore(store, Conversations(store, work))
    core.register("dsh_desktop", None)
    conv = core.conversations.active("owner")
    project = core.projects.for_conversation("owner", conv["id"])
    if phase == "resume":
        record = repos.active("owner", project["id"])
        if not record or Path(record["source"]) != source or len(store.list()) != 1:
            raise ValueError("不是独立测试环境")
        if store.recover() != 1:
            raise ValueError("没有待恢复的任务")
    else:
        record = repos.prepare("owner", project["id"], source)
    worker = install(core, work, provider, model, "local", attached=repos.active).solver
    assert worker.docker
    goal = f"【仓库修复】HTTP 请求里 replan 角色没有使用专用提示词，工具过滤也有回归，没有输入时不应提供 read_file。保留现有接口和其他行为。验收 {TEST} {SECOND}"
    job = core.submit("owner", "job", goal)
    if phase == "resume":
        with store.db() as db:
            assert (
                db.execute(
                    "select count(*) from task_timeline where kind='job_recovery' and text like '%resume%'"
                ).fetchone()[0]
                == 1
            )
    start = time.monotonic()
    if not await core.run_once():
        raise RuntimeError("未领取验收任务")
    assert core.submit("owner", "job", goal)["id"] == job["id"] and not await core.run_once()
    seconds = round(time.monotonic() - start, 3)
    final = store.get(job["id"], "owner")
    print(final["state"], final["error"], final["summary"], flush=True)
    assert final["state"] == "completed" and len(final["artifacts"]) == 1
    with zipfile.ZipFile(work / job["id"] / "outputs" / "changes.zip") as z:
        patch = z.read("changes.patch")
        report = json.loads(z.read("verification.json"))
    assert report["sha256"] == hashlib.sha256(patch).hexdigest()
    assert not git(source, "status", "--porcelain") and not repos.git(
        record["repository"], "status", "--porcelain"
    )
    assert report["baseline_failed"] >= 2
    assert report["commit"] == record["base_commit"]
    assert set(report["files"]) == {REGISTRY, "src/bluefish_agent/solver/transport.py"}
    git(source, "apply", "--check", "-", body=patch)
    git(source, "apply", "-", body=patch)
    for name in report["files"]:
        files[name] = (source / name).read_bytes().decode()
    check = run(None, files=files, tests=[TEST, SECOND], config=worker.docker)
    assert check["ok"] and check["ids"] == report["test_ids"]
    with store.db() as db:
        calls, tokens = db.execute(
            "select count(*),sum(total_tokens) from model_requests where parent=?", (job["id"],)
        ).fetchone()
        assert db.execute("select count(*) from events where kind='file-0'").fetchone()[0] == 1
        selected = json.loads(
            db.execute("select text from task_timeline where kind='repository_index'").fetchone()[0]
        )["selected"]
        if phase == "resume":
            assert (
                db.execute(
                    "select count(*) from task_timeline where kind='repository_baseline'"
                ).fetchone()[0]
                == 1
            )
            assert calls == report["attempts"]
    stats = {
        "phase": phase,
        "selected_files": selected,
        "model": model,
        "seconds": seconds,
        "calls": calls,
        "tokens": tokens,
        "source_files": len(files),
        "base": BASE,
        "baseline_failed": report["baseline_failed"],
        "tests": report["total"],
        "attempts": report["attempts"],
        "files": report["files"],
        "independent_passed": check["total"],
    }
    (root / "results.json").write_text(json.dumps(stats, indent=2) + "\n", "utf8")
    print(stats)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--phase", choices=("single", "seed", "resume"), default="single")
    args = parser.parse_args()
    asyncio.run(main(args.root.resolve(), args.config, args.phase))
