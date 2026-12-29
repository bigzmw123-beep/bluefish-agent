"""Feishu observations -> specialist packets. No recent QQ chat or global memory."""

import json
from contextlib import nullcontext
from ...contracts import TaskScope, delegation
from ...capabilities import REGISTRY
from ...agents.research import AGENT as RESEARCH
from ...agents.collaboration import AGENT as COLLABORATION
from ...agents.execution import AGENT as EXECUTION
from ...workflows.routing import specialist_for
from ...agent_core.model import DecisionError, InvalidDecision
from ...feishu_reader import ReadError

AGENTS = {agent.name: agent for agent in (RESEARCH, COLLABORATION, EXECUTION)}


class SpecialistPlanner:
    def __init__(self, model, tools, metrics=None):
        self.model, self.tools = model, tools
        self.metrics = metrics

    def __call__(self, data):
        role = specialist_for(data)
        agent = AGENTS[role]
        group = data["requester"].startswith("group:")
        allowed = REGISTRY.allowed(role, "feishu", group=group)
        relevant = agent.actions | {
            "colleague_reply",
            "attachment_received",
            "read_doc",
            "group_file_input",
        }
        steps = [
            {**item, "result": json.dumps(item.get("result", {}), ensure_ascii=False)[:3500]}
            for item in data["steps"]
            if item.get("tool") in relevant
        ][-4:]
        if role != "research":
            for step in steps:
                if step.get("tool") == "read_doc":
                    step["result"] = {"source": step.get("argument"), "body_available": True}
        need = data.get("material_need")
        facts = (
            {} if group or role == "execution" else self.tools.policy().get("responsibilities", {})
        )
        packet = {
            "conversation_type": "group" if group else "private",
            "goal": need["description"] + "；必须包含：" + "、".join(need["must_include"])
            if need
            else data["goal"],
            "material_subtask": bool(need),
            "steps": steps,
            "checked": data.get("checked", []),
            "material_refs": data.get("prepared_input_ids", []),
            "responsibility_facts": dict(list(facts.items())[:30]),
            "remaining_steps": max(0, 12 - data.get("step", 0)),
        }
        try:
            # Each specialist has an independent system prompt and action set.
            # The channel binding applies a narrower tool set for group tasks.
            span = nullcontext()
            if self.metrics:
                request = delegation(
                    TaskScope(
                        "feishu",
                        data.get("account", self.metrics.account),
                        data["requester"],
                        data["task_id"],
                    ),
                    role,
                    need["description"] if need else data["goal"],
                    revision=data.get("revision", 0),
                    step=data.get("step", 0),
                    epoch=data.get("delegation_epoch", 0),
                    group=group,
                )
                span = self.metrics.bind(request)
            with span as observation:
                try:
                    value = agent.decide(self.model, packet, allowed)
                except InvalidDecision:
                    # Validation rejected the output before dispatch. One correction
                    # is safe; transport failures and tool outcomes are never retried here.
                    value = agent.decide(
                        self.model,
                        {
                            **packet,
                            "decision_feedback": "上一输出无效。只返回一个JSON，action必须来自allowed_actions；需要其他角色时用delegate。",
                        },
                        allowed,
                    )
                if observation and observation.identity:
                    data["model_request_id"] = observation.identity
                return value
        except (DecisionError, ValueError):
            raise ReadError("子智能体未返回有效决策，进度已保留") from None
