"""Budgeted, schema-limited model decisions. No execution or channel tools."""

import asyncio
import json
from contextlib import asynccontextmanager, nullcontext

from ..agent_core.checkpoints import encode
from ..agent_core.model import InvalidDecision
from .registry import Registry


class Exhausted(Exception):
    pass


class DecisionBudget:
    """Reserve against simultaneous model calls. Only settled counters are checkpointed."""

    def __init__(self, state, calls, tokens):
        self.state = state
        self.calls = calls
        self.tokens = tokens
        self.pending = 0
        self.changed = asyncio.Condition()

    @asynccontextmanager
    async def reserve(self, agent, packet, schemas, observation):
        from .transport import SYSTEM_PROMPTS

        # UTF-8 bytes are a conservative estimate, plus framing and max output.
        charge = len(encode([SYSTEM_PROMPTS[agent], packet, schemas])) + 512 + 3500
        if charge > 28000:
            raise Exhausted("单次请求的上下文过大")
        async with self.changed:
            while True:
                if (
                    self.state["attempts"] >= self.calls
                    or self.state["spent"] + charge > self.tokens
                ):
                    raise Exhausted("达到协作模型调用或用量预算")
                if self.state["spent"] + self.pending + charge <= self.tokens:
                    break
                await self.changed.wait()
            self.pending += charge
            self.state["attempts"] += 1
        try:
            yield
        finally:
            async with self.changed:
                self.pending -= charge
                self.state["spent"] += observation.tokens or charge
                self.changed.notify_all()


def budget(worker, job, project):
    limit = worker.project_tokens if project else worker.file_tokens
    with worker.store.db() as db:
        row = db.execute(
            """SELECT coalesce(sum(coalesce(total_tokens,prompt_tokens+completion_tokens,
                 input_chars+3500)),0), count(*) FROM model_requests
               WHERE channel=? AND account=? AND principal=? AND parent=?
               AND source IN ('solver_http','project_http','review_http','replan_http','route_http','repository_http',
                               'coordinator_http','extractor_http','auditor_http')""",
            (worker.metrics.channel, job["scope"], job["scope"], job["id"]),
        ).fetchone()
    if row[0] >= limit or row[1] >= (24 if project else worker.steps):
        raise Exhausted("达到模型调用或用量预算")


async def invoke(worker, job, agent, packet, schemas, *, meter=None):
    worker.ensure_running(job)
    if meter is None:
        budget(worker, job, agent != "solver")
    with worker.metrics.bind(
        principal=job["scope"],
        account=job["scope"],
        parent=job["id"],
        agent=agent,
        source=agent + "_http",
    ) as observation:
        reservation = meter.reserve(agent, packet, schemas, observation) if meter else nullcontext()
        async with reservation:
            worker.ensure_running(job)
            result = await worker.choose(packet, schemas)
    worker.ensure_running(job)
    return result


async def decide(worker, job, agent, packet, name, description, fields, *, meter=None):
    from .project.contract import obj

    registry = await asyncio.to_thread(
        Registry,
        [{"name": name, "description": description, "parameters": obj(**fields), "run": None}],
    )
    tool, args = await invoke(
        worker, job, agent, {**packet, "mode": agent}, registry.schemas[:1], meter=meter
    )
    if tool != name:
        raise InvalidDecision("未返回指定判断")
    registry.validate(tool, args)
    return args


def failure(worker, job, kind, message, state="failed"):
    worker.store.trace(job["id"], "solver_failure", json.dumps({"category": kind}))
    worker.store.finish(job["id"], state, error=message)
