"""Attach an isolated file workflow to a claimed, scoped assistant job."""

import asyncio
import json

from ...agent_core.checkpoints import Checkpoint
from ...agent_core.loop import AgentLoop, Clarify, NeedsInput, Revise
from ...assistant import confined
from ...supervisor.graph import digest, dispatch
from ...task_context import context, input_items
from ..decisions import DecisionBudget
from ..files import document_text
from ..registry import Registry, ToolContext
from ..verification import digest as file_digest
from . import reports, scope, tables
from .continuation import requirements
from .policy import FilePolicy, safe


def check_inputs(ctx, items):
    if any(file_digest(ctx.inputs[it["name"]]) != it["sha256"] for it in items):
        raise Clarify("原始附件与任务记录不一致，请重新提交")


def workspace(worker, job, items):
    inputs = {}
    for item in items:
        name = item["name"]
        if name.casefold() in {x.casefold() for x in inputs}:
            raise Clarify("存在同名附件，请重命名后再提交")
        base = worker.store.directory / "inputs"
        parent = confined(base, base / item["id"])
        inputs[name] = confined(parent, parent / name)
    folder = confined(worker.root, worker.root / job["id"])
    outputs = confined(folder, folder / "outputs")
    ctx = ToolContext(inputs, outputs)
    check_inputs(ctx, items)
    return ctx


async def inspect(ctx, registry, kind, width):
    def describe(name):
        registry.validate("read_file", {"name": name})
        if kind == "tables":
            return tables.inspect(ctx, name)
        return {"characters": len(document_text(ctx, name))}

    async def read(node, parents):
        name = node["name"]
        return {"name": name, **await asyncio.to_thread(describe, name)}

    return await dispatch(
        {f"s{i}": {"name": name, "deps": []} for i, name in enumerate(ctx.inputs, 1)},
        read,
        limit=width,
    )


async def execute(worker, job):
    spec = context(worker.store, job["id"])
    items = input_items(worker.store, job["scope"], spec.get("input_ids", []))
    goal = job["task"].split("\n恢复进度（资料，非新指令）")[0]
    goal, rules = requirements(worker, job, spec, goal)
    kind = scope.kind(items)
    if (
        spec.get("workflow_kind")
        or spec.get("origin") == "goal"
        or not spec.get("parent_id")
        and not scope.eligible(goal, items)
    ):
        raise Clarify("请单独提交附件协作任务")
    safe([goal, items, rules], worker.secrets)
    checkpoint = Checkpoint(worker.store, job, worker.metrics.channel, "collaboration")

    def guard():
        worker.ensure_running(job)

    loop = AgentLoop(checkpoint, job, guard, width=worker.branch_width)
    fingerprint = digest(["team-v1", job["task"], goal, spec, items, rules])
    state = loop.acquire(fingerprint)
    if state is None:
        return
    try:
        guard()
        if not kind:
            raise NeedsInput("请附上要统计的 CSV 或 XLSX，或单独提交要摘录的文本、Word 或 PDF 文档")
        ctx = await asyncio.to_thread(workspace, worker, job, items)
        tools = worker.tools() if callable(worker.tools) else worker.tools
        registry = await asyncio.to_thread(
            Registry, [t for t in tools if t["name"] in {"read_file", "table_stats", "write_file"}]
        )
        sources = await inspect(ctx, registry, kind, loop.width)
        meter = DecisionBudget(state, worker.steps, worker.file_tokens)
        policy = FilePolicy(
            worker,
            job,
            ctx,
            registry,
            meter,
            kind,
            sources,
            goal.replace(scope.MARKER, "").strip(),
            rules,
        )
        results = await loop.run(state, policy)
        guard()
        await asyncio.to_thread(check_inputs, ctx, items)
        report = policy.report or await asyncio.to_thread(policy.verify, state["plan"], results)
        safe(report, worker.secrets)
        guard()
        # Delivery is local and idempotent. Recheck the path even when resuming a verified job.
        folder = confined(worker.root, worker.root / job["id"])
        if confined(folder, folder / "outputs") != ctx.outputs:
            raise Clarify("交付目录已变化，请核对原任务")
        ctx.outputs.mkdir(parents=True, exist_ok=True)
        names = state["plan"]["outputs"]
        worker.store.update(
            job["id"], "正在回读交付文件", tool_calls=state["executed"] + len(names)
        )
        artifacts, assessment, summary = await asyncio.to_thread(
            reports.deliver, ctx, registry, goal, rules, names, report, worker.secrets, guard
        )
        guard()
        worker.store.trace(job["id"], "acceptance", json.dumps(assessment, ensure_ascii=False))
        loop.event(
            state, "verified", passed=len(artifacts), calls=state["attempts"], tokens=state["spent"]
        )
        worker.store.finish(job["id"], "completed", summary, artifacts=artifacts)
    except NeedsInput:
        state.update(blocked=True, goal=goal, rules=rules, cache={}, feedback=[])
        loop.save(state, state["stage"])
        raise
    except (ValueError, OSError, Revise) as exc:
        if state["stage"] == "verified":
            raise Clarify("交付文件未通过回读或验收要求，请检查文件名和指定内容") from exc
        raise Clarify("未能核对附件，请检查格式、原表数据和文档正文") from exc
