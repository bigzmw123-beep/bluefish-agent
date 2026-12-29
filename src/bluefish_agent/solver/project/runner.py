"""Plan, implement, test, repair, then package. No host code execution."""

import asyncio
import json

from ...agent_core.model import InvalidDecision
from ...task_context import context
from ..docker_tool import DockerCodeError, DockerUnavailable, DockerCancelled, DockerLimit
from ..decisions import invoke
from ..transport import TransientDecision
from . import replanning
from . import contract, testing, marker, review, versions, code_index
from .checkpoint import Journal
from .delivery import deliver


class ProjectError(ValueError):
    pass


def start(worker, job, spec, journal):
    goal = job["task"].partition("\n恢复进度（资料，非新指令）")[0]
    tag = marker(goal)
    parent = spec.get("parent_id")
    if (tag and ("迭代" in tag[0] or "回滚" in tag[0])) or (not tag and parent):
        target = tag[1] if tag else None
        rollback = "回滚" in tag[0] if tag else False
        ref = parent or target
        change = goal.replace(tag[0], "", 1).strip() if tag else goal
        if not ref or (not rollback and target and target != ref):
            raise ProjectError("请指定唯一的工程版本")
        if rollback and change:
            raise ProjectError("回滚仅复验并恢复指定版本，修改需求请单独交办")
        try:
            return versions.revise(
                worker, job, spec, journal, ref, change, (target or ref) if rollback else ""
            )
        except ValueError as exc:
            raise ProjectError("无法沿用此版本，检查项目、目标编号和新增材料") from exc
    if tag and "续办" in tag[0]:
        ref = tag[1] or parent
        if not ref or (parent and ref != parent):
            raise ProjectError("请提供唯一的原工程任务编号")
        prior = journal.parent(ref, spec.get("project_id", ""))
        if prior["image"] != worker.docker.image_id:
            raise ProjectError("原工程使用的镜像已更换，请重新验收")
        prior.update(steps=0, retries=0)
        if prior["stage"] in {"repair", "replan"}:
            prior["repairs"] = 0
        prior["errors"] = 0
        return prior
    if parent:
        raise ProjectError("新工程须独立交办，恢复原任务请用【工程续办】")
    files, cases, hidden = contract.inputs(worker.store, job, spec, worker.secrets)
    contract.clean(goal, worker.secrets)
    return dict(
        stage="plan",
        goal=goal,
        image=worker.docker.image_id,
        files=files,
        cases=cases,
        holdout=hidden,
        review_required=bool(hidden or worker.independent_review),
        review_source="任务附件" if hidden else "模型独立出题与复算",
        modules={},
        case_source="任务附件" if cases else "规划模型",
        feedback="",
        verified="",
        runs=0,
        repairs=0,
        errors=0,
        passed=0,
        acceptance=spec.get("acceptance", []),
    )


async def propose(worker, job, state):
    registry, schemas = await asyncio.to_thread(
        contract.contract, state["stage"], bool(state["cases"]), bool(state.get("iteration"))
    )
    packet = code_index.packet(state)
    if state.get("iteration"):
        worker.store.trace(
            job["id"],
            "project_context",
            json.dumps(
                dict(
                    stage=state["stage"],
                    available=len(contract.encode(state["files"])),
                    selected=len(contract.encode(packet["files"])),
                    modules=list(packet["files"]),
                )
            ),
        )
    name, args = await invoke(worker, job, "project", packet, schemas)
    worker.ensure_running(job)
    if name != schemas[0]["function"]["name"]:
        raise ValueError("只允许调用当前工程步骤工具")
    registry.validate(name, args)
    planning = state["stage"] == "plan"
    if not planning and state.get("failed_sources"):
        changed = {entry["name"]: entry["source"] for entry in args["files"]}
        if review.source_id(state["files"] | changed) in state["failed_sources"]:
            raise ValueError("该版本已经失败，请更换修复方法")
    repairing = state["stage"] == "repair"
    if repairing and state.get("repair_plan"):
        allowed = set(state["repair_plan"]["targets"])
        if any(entry["name"] not in allowed for entry in args["files"]):
            raise ValueError("只能修改当前修复计划内的模块")
    if state.get("iteration") and not planning:
        if any(
            entry["name"] in state["files"] and entry["name"] not in packet["files"]
            for entry in args["files"]
        ):
            state["load_next"] = [
                entry["name"] for entry in args["files"] if entry["name"] in state["files"]
            ]
            raise ValueError("下一轮会加载所需文件，请核对源码后修改")
    contract.apply(state, args, worker.secrets)
    state.pop("load_next", None)
    if repairing:
        state["repaired_modules"] = sorted(entry["name"] for entry in args["files"])
    if planning and state.get("review_required"):
        state["stage"] = "review"
    elif planning and state.get("iteration"):
        state["stage"] = "write"


async def model_step(worker, job, state):
    stage = state["stage"]
    if stage == "replan":
        await replanning.plan(worker, job, state)
        return
    if stage == "review":
        try:
            if state["holdout"]:
                review.distinct(state["cases"], state["holdout"])
            else:
                state["holdout"] = await review.generate(worker, job, state)
                if worker.adaptive:
                    state["review_source"] = "独立出题与容器参考程序交叉核对"
            state["stage"] = (
                "test"
                if not state.get("iteration") and state["modules"].keys() == state["files"].keys()
                else "write"
            )
            state["errors"] = 0
        except (DockerCancelled, DockerLimit, DockerUnavailable):
            raise
        except (ValueError, InvalidDecision) as exc:
            state["errors"] += 1
            if state["holdout"] or state["errors"] >= 2:
                raise ProjectError(
                    "无法确认独立验收样例，请提供与公开样例不同的 holdout.json"
                ) from exc
    else:
        try:
            await propose(worker, job, state)
            if stage == "repair":
                state["repairs"] += 1
            state["errors"] = 0
        except (InvalidDecision, ValueError) as exc:
            state["errors"] += 1
            if state["errors"] >= 3:
                raise ProjectError("无法取得有效的工程方案或源码，已保存检查点") from exc
            state["feedback"] = str(exc)[:180]
            if worker.adaptive and stage == "repair":
                state["stage"] = "replan"


async def execute(worker, job):
    store = worker.store
    key = job["id"]
    spec = context(store, key)
    journal = Journal(store, job, worker.metrics.channel)
    tag = marker(job["task"])
    if tag and "历史" in tag[0]:
        key_ref = tag[1] or spec.get("parent_id", "")
        if not key_ref or spec.get("parent_id") and spec["parent_id"] != key_ref:
            raise ProjectError("请指定唯一的工程编号")
        try:
            text = versions.summary(journal, key_ref, spec.get("project_id", ""))
        except ValueError as exc:
            raise ProjectError("无法读取此工程历史") from exc
        store.finish(key, "completed", text)
        return
    if not worker.docker:
        raise ProjectError("当前渠道未配置工程容器")
    try:
        initial = None if journal.exists() else start(worker, job, spec, journal)
        state = journal.acquire(initial)
    except ProjectError:
        raise
    except ValueError as exc:
        raise ProjectError("工程初始化失败，检查任务编号、授权与附件格式") from exc
    if state is None:
        return
    contract.clean(state, worker.secrets)
    if state["image"] != worker.docker.image_id:
        raise ProjectError("运行镜像已变更，停止恢复")
    while state.get("steps", 0) < 24:
        state["steps"] = state.get("steps", 0) + 1
        worker.ensure_running(job)
        stage = state["stage"]
        progress = {
            "plan": "设计模块并确定测试",
            "review": "独立设计与复算验收用例",
            "write": "编写模块",
            "test": "在隔离容器中运行测试",
            "replan": "根据失败用例重新规划修复",
            "repair": "修复未通过的用例",
            "verified": "打包已通过测试的版本",
        }
        store.update(key, progress[stage], tool_calls=state["runs"])
        if stage == "verified":
            try:
                if state.get("version", {}).get("id") != key:
                    try:
                        await asyncio.to_thread(
                            versions.publish, journal, spec.get("project_id", ""), state
                        )
                    except ValueError as exc:
                        raise ProjectError(
                            "Git 快照未写入，请核对 Git 和本地版本目录后续办"
                        ) from exc
                    worker.ensure_running(job)
                    journal.save(state)
                files = await asyncio.to_thread(deliver, worker.root, job, state, worker.secrets)
            except ProjectError:
                raise
            except ValueError as exc:
                raise ProjectError("交付检查失败，已保留通过测试的快照") from exc
            worker.ensure_running(job)
            n = len(state["cases"]) + len(state.get("holdout", []))
            store.trace(
                key,
                "project_verified",
                json.dumps(
                    dict(
                        tests=n,
                        fix=replanning.verified_fix(state),
                        holdout=len(state.get("holdout", [])),
                        digest=state["verified"],
                        runs=state["runs"],
                    )
                ),
            )
            store.finish(
                key,
                "completed",
                f"工程 v{state['version']['number']}（{key}）已交付 {len(state['files'])} 个 Python 模块，{n}/{n} 个用例通过。",
                artifacts=files,
            )
            return
        if stage in {"repair", "replan"} and state["repairs"] >= 3:
            raise ProjectError(
                f"修复达到上限，最后通过 {state['passed']}/{len(state['cases']) + len(state.get('holdout', []))} 个用例，未交付"
            )
        journal.save(state, busy=True)
        if stage == "test":
            try:
                versions.merge(state)
            except ValueError as exc:
                raise ProjectError("新增用例与历史验收冲突，保留原版本") from exc
            blind = False
            try:
                result = await testing.check(worker, job, state["files"], state["cases"])
                if not result["failures"] and state.get("holdout"):
                    blind = True
                    result = await testing.check(worker, job, state["files"], state["holdout"])
            except DockerCodeError as exc:
                result = {"passed": 0, "failures": [str(exc)]}
            except DockerUnavailable as exc:
                if "清理" in str(exc):
                    state["blocked"] = True
                    journal.save(state, busy=True)
                raise
            worker.ensure_running(job)
            state["runs"] += 1
            state["passed"] = result["passed"] + (len(state["cases"]) if blind else 0)
            if result["failures"]:
                if state.get("restore"):
                    raise ProjectError("历史版本未通过复验，已停止回滚")
                # Never copy a guest exception or output from a private case into the writer's prompt.
                feedback = ["独立验收未通过"] if blind else result["failures"]
                signature = review.strategy(state, feedback, blind)
                state.setdefault("failed_sources", []).append(review.source_id(state["files"]))
                store.trace(
                    key,
                    "project_failure",
                    json.dumps(
                        dict(
                            category=state["diagnosis"]["category"],
                            signature=signature,
                            occurrences=state["diagnosis"]["occurrences"],
                        )
                    ),
                )
                state.update(
                    stage="replan" if worker.adaptive else "repair",
                    feedback=feedback,
                    test_feedback=feedback,
                )
            else:
                state.update(stage="verified", verified=testing.fingerprint(state), feedback="")
        else:
            try:
                await model_step(worker, job, state)
            except DockerUnavailable as exc:
                if "清理" in str(exc):
                    state["blocked"] = True
                    journal.save(state, busy=True)
                raise
            except TransientDecision:
                if not worker.adaptive or state.get("retries", 0) >= 2:
                    raise
                state["retries"] = state.get("retries", 0) + 1
                journal.save(state)
                store.trace(
                    key, "project_retry", json.dumps(dict(stage=stage, attempt=state["retries"]))
                )
                await asyncio.sleep(2 ** (state["retries"] - 1))
                continue
        journal.save(state)
    raise ProjectError("达到工程步骤上限，已保留检查点")
