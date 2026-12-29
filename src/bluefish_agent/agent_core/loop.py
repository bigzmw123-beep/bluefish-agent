"""Bounded, checkpointed decision loop. Only read-only work belongs inside the DAG."""

import json
import re
from dataclasses import dataclass
from typing import Protocol

from ..supervisor.graph import Journal, check_dependencies, digest, dispatch
from .checkpoints import encode


class Clarify(Exception):
    """No safe way forward without more input. Text must be suitable for the caller."""


class NeedsInput(Clarify):
    """A requester can supply missing information in a scoped follow-up."""


class Revise(Exception):
    """Actionable feedback for the planner, never an instruction to run arbitrary tools."""


@dataclass(frozen=True)
class Node:
    key: str
    role: str
    args: dict
    deps: tuple[str, ...] = ()


class Policy(Protocol):
    """Models suggest intent. Trusted code compiles it into allowed roles and scopes."""

    async def plan(self, previous: dict, feedback: list[str]) -> dict: ...
    def nodes(self, plan: dict) -> list[Node]: ...
    async def act(self, node: Node, inputs: dict) -> dict: ...
    async def review(self, plan: dict, results: dict) -> bool: ...


def compile_graph(nodes, limit):
    if not 1 <= len(nodes) <= limit:
        raise Revise("拆分数量超出范围")
    graph = {}
    for node in nodes:
        if (
            not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", node.key)
            or node.key in graph
            or len(set(node.deps)) != len(node.deps)
            or not re.fullmatch(r"[a-z][a-z_]{0,31}", node.role)
        ):
            raise Revise("请检查重复节点、角色或依赖")
        graph[node.key] = {"node": node, "deps": node.deps}
    try:
        return check_dependencies(graph)
    except ValueError:
        raise Revise("依赖缺失或成环，请重新拆分") from None


class AgentLoop:
    """Exactly one owner, immutable evidence per revision, no channel or delivery authority."""

    def __init__(self, checkpoint, job, guard, *, rounds=3, width=3, max_nodes=12):
        if type(width) is not int or not 1 <= width <= 3:
            raise ValueError("并行度须为 1 至 3")
        self.checkpoint = checkpoint
        self.store = checkpoint.store
        self.journal = Journal(self.store, checkpoint.channel, job)
        self.key = job["id"]
        self.guard = guard
        self.rounds, self.width, self.max_nodes = rounds, width, max_nodes

    def acquire(self, fingerprint):
        state = self.checkpoint.acquire(
            {
                "stage": "plan",
                "fingerprint": fingerprint,
                "runs": 0,
                "executed": 0,
                "reused": 0,
                "plan": {},
                "feedback": [],
                "cache": {},
                "attempts": 0,
                "spent": 0,
            }
        )
        if state is not None and state.get("fingerprint") != fingerprint:
            raise Clarify("任务或资料已变化，请核对后重新提交")
        return state

    def save(self, state, stage, *, busy=False):
        self.guard()
        state["stage"] = stage
        if len(encode(state)) > 1_000_000:
            raise Clarify("协作结果过大，请减少分组或拆分材料")
        self.checkpoint.save(state, busy=busy)

    def event(self, state, phase, **extra):
        self.store.trace(
            self.key,
            "agent_loop",
            json.dumps(
                dict(
                    stage=phase,
                    round=state["runs"],
                    executed=state["executed"],
                    reused=state["reused"],
                    **extra,
                )
            ),
        )

    async def step(self, state, key, role, deps, operation):
        self.guard()
        result = await self.journal.call(
            key, role, deps, [state["fingerprint"], state["runs"]], operation, retain=False
        )
        self.guard()
        return result

    def revise(self, state, problems):
        self.event(state, "replan", status="rejected", failed=len(problems))
        if state["runs"] >= self.rounds:
            raise Clarify("已达调整上限，仍未通过核验，请明确资料范围和交付要求")
        state["feedback"] = [s[:240] for s in problems[: self.max_nodes]]
        self.save(state, "plan")

    async def execute(self, state, policy, graph):
        previous = state["cache"]
        cache = {}
        errors = {}
        reused_before = state["reused"]

        async def run(entry, inputs):
            self.guard()
            node = entry["node"]
            if any(dep not in cache for dep in node.deps):
                return None  # blocked by failed evidence, independent siblings still run
            parents = [(k, cache[k]["signature"], digest(inputs[k])) for k in node.deps]
            signature = digest([node.role, node.args, parents])
            if node.key in previous and previous[node.key]["signature"] == signature:
                state["reused"] += 1
                cache[node.key] = previous[node.key]
                return cache[node.key]["value"]
            state["executed"] += 1
            try:
                value = await self.step(
                    state, node.key, node.role, node.deps, lambda: policy.act(node, inputs)
                )
            except Revise as exc:
                errors[node.key] = str(exc)
                return None
            if not isinstance(value, dict) or len(encode(value)) > 280_000:
                raise Clarify("子任务没有返回可核对的结果或结果过大")
            cache[node.key] = {"signature": signature, "value": value}
            return value

        await dispatch(graph, run, limit=self.width)
        state["cache"] = cache
        self.event(
            state,
            "execute",
            passed=len(cache),
            failed=len(errors),
            hits=state["reused"] - reused_before,
        )
        return [f"{k} {errors[k]}" for k in graph if k in errors]

    async def run(self, state, policy: Policy):
        while state["stage"] != "verified":
            stage = state["stage"]
            self.save(state, stage, busy=True)
            try:
                if stage == "plan":
                    state["runs"] += 1
                    if state["runs"] > self.rounds:
                        raise Clarify("超过最大规划轮数")
                    self.store.update(
                        self.key,
                        "正在根据核验结果调整计划" if state["feedback"] else "正在分析目标和附件",
                    )
                    proposed = await self.step(
                        state,
                        "coordinator",
                        "coordinator",
                        (),
                        lambda: policy.plan(state["plan"], state["feedback"]),
                    )
                    compile_graph(policy.nodes(proposed), self.max_nodes)
                    if state["plan"] and proposed == state["plan"] and state.get("rejected"):
                        raise Clarify("两次计划相同，未解决验收问题，请补充要求")
                    state.update(plan=proposed, rejected=False)
                    self.save(state, "execute")
                elif stage == "execute":
                    self.store.update(self.key, "正在并行核对资料")
                    graph = compile_graph(policy.nodes(state["plan"]), self.max_nodes)
                    problems = await self.execute(state, policy, graph)
                    if problems:
                        self.revise(state, problems)
                    else:
                        self.save(state, "review")
                elif stage == "review":
                    self.store.update(self.key, "正在独立复核结果")
                    results = self.results(state)
                    state["rejected"] = True
                    approved = await self.step(
                        state,
                        "auditor",
                        "auditor",
                        tuple(results),
                        lambda values=results: policy.review(state["plan"], values),
                    )
                    if approved is not True:
                        raise Revise("独立验收未通过")
                    state.update(passed=len(results), rejected=False, feedback=[])
                    self.save(state, "verified")
                else:
                    raise Clarify("协作进度异常，请核对任务")
            except Revise as exc:
                self.revise(state, [str(exc)])
        self.guard()
        return self.results(state)

    @staticmethod
    def results(state):
        return {key: item["value"] for key, item in state["cache"].items()}
