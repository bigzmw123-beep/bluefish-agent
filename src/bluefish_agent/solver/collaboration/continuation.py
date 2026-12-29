"""Follow-ups create a fresh execution. Never unlock or replay a terminal job."""

from ...agent_core.checkpoints import unpack
from ...agent_core.loop import Clarify
from ...task_context import context
from ...task_lifecycle import directive
from .scope import EXTERNAL


def waiting(db, parent, scope):
    return bool(
        parent
        and db.execute(
            "SELECT 1 FROM jobs WHERE id=? AND scope=? AND state='needs_clarification'",
            (parent, scope),
        ).fetchone()
    )


def requirements(worker, job, spec, goal):
    rules = spec.get("acceptance", [])
    parent = spec.get("parent_id")
    if not parent:
        return goal, rules
    with worker.store.db() as db:
        row = db.execute(
            "SELECT * FROM collaboration_runs WHERE job=? AND scope=? AND channel=? AND busy=0",
            (parent, job["scope"], worker.metrics.channel),
        ).fetchone()
        if not row or not waiting(db, parent, job["scope"]):
            raise Clarify("没有可继续的附件协作记录，请核对任务")
        previous = unpack(row, job["scope"], worker.metrics.channel)
    original = context(worker.store, parent)
    if (
        not previous.get("blocked")
        or not previous.get("goal")
        or any(
            original.get(k, "") != spec.get(k, "")
            for k in ("project_id", "conversation_id", "origin")
        )
        or not set(original.get("input_ids", [])) <= set(spec.get("input_ids", []))
    ):
        raise Clarify("原任务的会话、项目或附件不匹配，已停止续办")
    new = directive(goal)["text"].strip()
    if not new or EXTERNAL.search(new):
        raise Clarify("请直接补充统计或摘录要求，外部操作需要单独提交")
    old = previous["goal"]
    if new != old and not new.startswith(old + "\n"):
        new = old + "\n补充要求：" + new
    if len(new) > 6000:
        raise Clarify("累计要求超过 6000 字，请精简后作为独立任务提交")
    old_rules = previous.get("rules", [])
    rules = old_rules + [rule for rule in rules if rule not in old_rules]
    if len(rules) > 10:
        raise Clarify("累计验收要求过多，请整理后再提交")
    return new, rules
