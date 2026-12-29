"""Reproduce, rank modules, edit, retest and deliver a reviewable patch."""

import ast
import asyncio
import hashlib
import io
import json
import re
import zipfile

from ...agent_core.model import InvalidDecision
from ...agent_core.checkpoints import Checkpoint
from ...assistant import artifacts_in, confined
from ...task_context import context
from ..decisions import decide
from ..docker_tool import DockerCodeError
from ..project import contract
from ..registry import ToolContext
from . import MARK, RepoError, index, snapshot, testing


def safe(data, secrets):
    try:
        contract.clean(data, secrets)
    except ValueError as exc:
        raise RepoError("候选资料含疑似密钥，已停止") from exc
    if re.search(
        r"gh[pousr]_[\w]{24,}|github_pat_[\w]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----", str(data)
    ):
        raise RepoError("候选资料含疑似凭据，已停止")


def apply(files, edits):
    changed = files.copy()
    for edit in edits:
        name = edit["path"]
        before = edit["before"]
        if (
            name not in files
            or index.is_test(name)
            or not before.strip()
            or changed[name].count(before) != 1
            or before == edit["after"]
        ):
            raise ValueError("替换片段必须逐字匹配完整且唯一的原文，并包含实际变化")
        changed[name] = changed[name].replace(before, edit["after"], 1)
    if changed == files or sum(map(len, changed.values())) > 45000:
        raise ValueError("源码无变化或超出限制")
    for path, text in changed.items():
        if files[path] != text:
            if not text.strip():
                raise ValueError("不可清空模块")
            try:
                ast.parse(text.lstrip("\ufeff"))
            except (SyntaxError, ValueError, RecursionError) as exc:
                raise ValueError("替换后 Python 语法不正确") from exc
    return changed


def deliver(worker, job, patch, report):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(zipfile.ZipInfo("changes.patch"), patch)
        archive.writestr(zipfile.ZipInfo("verification.json"), contract.encode(report))
    folder = confined(worker.root, worker.root / job["id"])
    folder.mkdir(parents=True, exist_ok=True)
    out = confined(folder, folder / "outputs")
    out.mkdir(exist_ok=True)
    path = confined(out, out / "changes.zip")
    if path.exists():
        if path.read_bytes() != data.getvalue():
            raise RepoError("交付目录已有不同补丁，已停止覆盖")
    else:
        with path.open("xb") as target:
            target.write(data.getvalue())
    artifacts = artifacts_in(folder, worker.secrets)
    if len(artifacts) != 1 or artifacts[0]["sha256"] != hashlib.sha256(data.getvalue()).hexdigest():
        raise RepoError("交付文件回读失败")
    return artifacts


async def propose(worker, job, packet):
    safe(packet, worker.secrets)
    edits = contract.array(
        contract.obj(
            path={"type": "string", "enum": list(packet["files"])},
            before={"type": "string", "minLength": 1, "maxLength": 4000},
            after={"type": "string", "maxLength": 4000},
        )
    )
    response = await decide(
        worker,
        job,
        "repository",
        packet,
        "edit_python",
        "分析失败原因，提交一组最小的源码替换。before 必须是当前文件中唯一的原文，after 为新代码。按顺序应用。可修改多个模块。",
        {"edits": edits},
    )
    safe(response, worker.secrets)
    return apply(packet["files"], response["edits"])


async def execute(worker, job, binding):
    store = worker.store
    key = job["id"]
    spec = context(store, key)
    project = spec.get("project_id")
    goal = job["task"].split("\n恢复进度（资料，非新指令）")[0].strip()
    if (
        not binding
        or not project
        or worker.metrics.channel not in {"qq", "local"}
        or spec.get("origin")
        or spec.get("parent_id")
        or spec.get("input_ids")
        or spec.get("workflow_kind")
        or spec.get("acceptance")
        or spec.get("kind") == "chat"
        or not goal.startswith(MARK)
        or "【DSH】" in goal
    ):
        raise RepoError("请在已授权仓库的项目中独立交办【仓库修复】，仅支持本机和 QQ 管理入口")
    if not worker.docker:
        raise RepoError("当前渠道未配置本机 Docker")

    def current():
        return snapshot.current(worker, job, project, binding)

    store.update(key, "读取授权 Git 快照")
    path, commit = await asyncio.to_thread(current)
    files = await asyncio.to_thread(snapshot.read, path, commit)
    tests = index.suites(goal, files)

    async def check(sources):
        worker.ensure_running(job)
        result = await worker.run_container(
            testing.run,
            ToolContext({}, worker.root),
            job,
            {"files": sources, "tests": tests, "config": worker.docker},
        )
        worker.ensure_running(job)
        return result

    journal = Checkpoint(store, job, worker.metrics.channel, "repository")
    identity = {
        "project": project,
        "workspace": binding["id"],
        "commit": commit,
        "tests": tests,
        "image": worker.docker.image_id,
        "goal_hash": hashlib.sha256(goal.encode()).hexdigest(),
    }
    try:
        state = journal.acquire(
            {"identity": identity, "stage": "baseline", "attempt": 0, "runs": 0}
        )
    except ValueError as exc:
        raise RepoError("仓库检查点身份或完整性校验失败") from exc
    if state is None:
        return
    if state.get("identity") != identity:
        raise RepoError("授权、任务、提交或容器已变化，请核对后重新交办")
    if state["stage"] == "baseline":
        store.update(key, "在容器复现仓库问题")
        journal.save(state, busy=True)
        try:
            baseline = await check(files)
        except DockerCodeError as exc:
            raise RepoError("无法加载原测试，请检查 unittest 文件、依赖和导入路径") from exc
        store.trace(
            key,
            "repository_baseline",
            json.dumps({"tests": baseline["total"], "failed": baseline["failed"]}),
        )
        if baseline["ok"]:
            store.finish(
                key,
                "completed",
                f"所选 {baseline['total']} 项测试均已通过，未复现问题，未生成补丁。",
            )
            return
        selected = await asyncio.to_thread(
            index.select, files, goal, tests, str(baseline["details"])
        )
        safe(baseline, worker.secrets)
        store.trace(
            key,
            "repository_index",
            json.dumps(
                {
                    "available": len(files),
                    "selected": len(selected),
                    "source_chars": sum(map(len, selected.values())),
                }
            ),
        )
        state.update(
            stage="propose",
            baseline=baseline,
            best=baseline["failed"],
            feedback=baseline["details"],
            hint="",
            paths=list(selected),
            changes={},
            seen=[digest(selected)],
            runs=1,
        )
        journal.save(state)
    original = {name: files[name] for name in state["paths"]}
    examples = {k: files[k][:4000] for k in tests[:3]}
    while state["stage"] != "verified":
        worker.ensure_running(job)
        if state["stage"] == "propose":
            if state["attempt"] >= 3:
                raise RepoError("三轮内未通过原测试，未交付补丁，工作副本未修改")
            state["attempt"] += 1
            store.update(key, f"第 {state['attempt']} 轮定位并修复仓库问题")
            journal.save(state, busy=True)
            await prepare_candidate(worker, job, state, original, goal, examples)
        elif state["stage"] == "test":
            store.update(key, "在全新容器中复测")
            journal.save(state, busy=True)
            await retest(worker, job, state, files, check)
        else:
            raise RepoError("不支持的仓库恢复阶段")
        journal.save(state)
    changes = state["changes"]
    patch = await asyncio.to_thread(snapshot.patch, original, changes)
    safe(patch.decode(), worker.secrets)
    if await asyncio.to_thread(current) != (path, commit):
        raise RepoError("测试期间基准版本变化，请重新交办")
    worker.ensure_running(job)
    result = state["baseline"]
    report = {
        "commit": commit,
        "sha256": hashlib.sha256(patch).hexdigest(),
        "tests": tests,
        "files": sorted(changes),
        "image": worker.docker.image_id,
        "total": result["total"],
        "baseline_failed": result["failed"],
        "failed": 0,
        "attempts": state["attempt"],
        "test_ids": result["ids"],
        "replayed": True,
    }
    artifacts = deliver(worker, job, patch, report)
    store.finish(
        key,
        "completed",
        f"修复 {len(changes)} 个文件，{result['total']} 项测试通过。补丁已复验，未写入仓库。",
        artifacts=artifacts,
    )


def digest(files):
    return hashlib.sha256(contract.encode(files)).hexdigest()


async def prepare_candidate(worker, job, state, original, goal, examples):
    packet = {
        "goal": goal,
        "files": original | state["changes"],
        "tests": examples,
        "failures": state["feedback"],
        "feedback": state["hint"],
    }
    try:
        candidate = await propose(worker, job, packet)
    except RepoError:
        raise
    except (ValueError, InvalidDecision):
        state["hint"] = "上轮片段未通过校验，逐字核对唯一片段、文件名和新代码语法。"
        return
    signature = digest(candidate)
    if signature in state["seen"]:
        state["hint"] = "这个版本已经失败，请更换修复方案。"
        return
    state["seen"].append(signature)
    changes = {k: v for k, v in candidate.items() if original[k] != v}
    safe(changes, worker.secrets)
    state.update(stage="test", candidate=changes)


async def retest(worker, job, state, files, check):
    changes = state.pop("candidate")
    state["runs"] += 1
    state["stage"] = "propose"
    try:
        result = await check(files | changes)
    except DockerCodeError:
        state["hint"] = "上轮修改导致测试无法加载，已回退。请检查语法和模块依赖。"
        return
    baseline = state["baseline"]
    if (result["ids"], result["total"]) != (baseline["ids"], baseline["total"]):
        raise RepoError("测试集合发生变化，已停止交付")
    worker.store.trace(
        job["id"],
        "repository_test",
        json.dumps(
            {
                "attempt": state["attempt"],
                "tests": result["total"],
                "failed": result["failed"],
                "files": len(changes),
            }
        ),
    )
    if result["ok"]:
        state.update(stage="verified", changes=changes, passed=result["total"])
    elif result["failed"] <= state["best"]:
        safe(result["details"], worker.secrets)
        state.update(
            best=result["failed"],
            changes=changes,
            feedback=result["details"],
            hint="仍有失败用例，继续修复当前版本。",
        )
    else:
        state["hint"] = "上轮增加了失败用例，已回退到之前版本，请调整方案。"
