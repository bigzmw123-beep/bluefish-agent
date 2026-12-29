"""Plan, work and review contracts. No role receives a desktop or messaging tool."""

import asyncio
import json
import re

from ...agent_core.loop import Clarify, NeedsInput, Revise
from ...agent_core.model import InvalidDecision
from ..decisions import decide
from ..files import document_text
from ..project.contract import clean, obj
from ..registry import ToolContext
from ..transport import TransientDecision
from . import excerpts, reports, tables

SHORT = {"type": "string", "maxLength": 140}
FIELD = {"type": "string", "minLength": 1, "maxLength": 120}


def array(item, maximum, minimum=0):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": maximum}


def contract(kind, sources):
    source = {"type": "string", "enum": list(sources)}
    fields = {
        "action": {"type": "string", "enum": ["plan", "clarify"]},
        "question": SHORT,
        "outputs": array(FIELD, 3),
    }
    if kind == "tables":
        binding = obj(source=source, column=FIELD, group_by=SHORT)
        fields["metrics"] = array(
            obj(
                label={**FIELD, "maxLength": 36},
                bindings=array(binding, len(sources), len(sources)),
            ),
            2,
        )
    else:
        fields["questions"] = array(obj(source=source, question=FIELD), len(sources))
    return fields


def user_question(reason):
    if not reason.strip() or re.search(
        r"[\r\n]|https?://|@|密钥|密码|令牌|口令|凭据|执行命令|发送到|转发|加群|扫码|授权码",
        reason,
        re.IGNORECASE,
    ):
        return "请补充需要查找的资料、字段名称或交付要求"
    return "需要补充信息：" + reason.strip()[:140]


def safe(value, secrets):
    try:
        clean(value, secrets)
    except ValueError:
        raise Clarify("资料中含疑似凭据，请脱敏后重试") from None


class FilePolicy:
    def __init__(self, worker, job, ctx, registry, meter, kind, sources, goal, rules):
        self.worker, self.job = worker, job
        self.ctx, self.registry, self.meter = ctx, registry, meter
        self.kind, self.sources = kind, sources
        self.goal, self.rules = goal, rules
        self.report = None

    async def ask(self, role, packet, name, description, fields):
        safe([packet, fields], self.worker.secrets)
        for attempt in range(2):
            try:
                answer = await decide(
                    self.worker, self.job, role, packet, name, description, fields, meter=self.meter
                )
            except TransientDecision:
                if attempt:
                    raise
                self.worker.store.trace(
                    self.job["id"], "agent_loop", json.dumps({"stage": "retry"})
                )
                await asyncio.sleep(0.2)
                continue
            except (InvalidDecision, ValueError):
                raise Revise("请严格按本次工具的字段、长度和枚举值提交") from None
            safe(answer, self.worker.secrets)
            return answer

    async def plan(self, previous, feedback):
        body = {
            "goal": self.goal,
            "kind": self.kind,
            "inventory": self.sources,
            "required_files": [rule["file"] for rule in self.rules],
        }
        if feedback:
            body.update(previous=previous, feedback=feedback)
        plan = await self.ask(
            "coordinator",
            body,
            "plan_work",
            "按附件短编号安排工作，缺资料时 clarify，数组留空。",
            contract(self.kind, self.sources),
        )
        if plan["action"] == "clarify":
            raise NeedsInput(user_question(plan["question"]))
        reports.check_names(self.ctx, self.goal, self.rules, plan["outputs"])
        return {k: v for k, v in plan.items() if k not in ("action", "question")}

    def nodes(self, plan):
        if self.kind == "tables":
            return tables.nodes(plan["metrics"], self.sources)
        return excerpts.nodes(plan["questions"], self.sources)

    async def act(self, node, inputs):
        if node.role == "reduce":
            if self.kind == "tables":
                return tables.merge(node.args["label"], inputs)
            return excerpts.collect(self.sources, inputs)
        source = self.sources[node.args["source"]]
        name = source["name"]
        scoped = ToolContext({name: self.ctx.inputs[name]}, self.ctx.outputs)
        if node.role == "statistics":
            args = {"name": name, "column": node.args["column"], "group_by": node.args["group_by"]}
            tool = self.registry.validate("table_stats", args)
            try:
                return await asyncio.to_thread(tables.statistics, tool, scoped, source, node.args)
            except ValueError:
                raise Clarify("统计列含公式、数值超出范围或分组超过限制，请核对原表") from None
        if node.role != "extractor":
            raise Clarify("协作角色不可用")
        question = node.args["question"]
        text = await asyncio.to_thread(document_text, scoped, name)
        selected = await asyncio.to_thread(excerpts.passages, text, question)
        response = await self.ask(
            "extractor",
            {"question": question, "document": selected},
            "cite_text",
            "只摘取连续原文，每条最多 220 个字。",
            {"quotes": {**array({**FIELD, "maxLength": 220}, 4), "uniqueItems": True}},
        )
        return excerpts.evidence(text, selected, response["quotes"])

    def verify(self, plan, results):
        if self.kind == "tables":
            return tables.verify(self.ctx, self.sources, plan["metrics"], results)
        return excerpts.verify(self.ctx, self.sources, plan["questions"], results)

    async def review(self, plan, results):
        report = await asyncio.to_thread(self.verify, plan, results)
        safe(report, self.worker.secrets)
        packet = {"goal": self.goal, "inventory": self.sources, "delivery": plan}
        if self.kind == "excerpts":
            packet["evidence"] = report["sources"]
        else:
            # No row values or group names leave the local statistics tools.
            packet["checked"] = [
                {"rows": m["overall"]["count"], "groups": len(m["groups"])}
                for m in report["metrics"]
            ]
        result = await self.ask(
            "auditor",
            packet,
            "assess_work",
            "独立核对交付与原始要求。",
            {"verdict": {"type": "string", "enum": ["pass", "revise", "clarify"]}, "reason": SHORT},
        )
        if result["verdict"] == "clarify":
            raise NeedsInput(user_question(result["reason"]))
        if result["verdict"] == "revise":
            raise Revise(result["reason"] or "请核对目标和材料范围")
        self.report = report
        return True
