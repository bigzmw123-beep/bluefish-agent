"""Turn a computer clarification into a durable wait on the original Feishu task."""

import json
import time

from .policy import PROFILE
from .replies import result
from .task_store import add_requirement


def ask(repository, sender, account, row, final, revision):
    task = row["task"]
    with repository.edit(account, task) as tx:
        if not tx.can_update(revision, ("delegated",)):
            return False
        data = json.loads(tx.plan()["data"])
        current = tx.execution()
        transport = tx.transport()
        if (
            not current
            or current["job"] != row["job"]
            or current["scope"] != row["scope"]
            or PROFILE.scope(account, data["requester"]) != row["scope"]
            or not transport
            or transport["state"] in ("cancelled", "completed", "reply_failed")
            or transport["claim"] != row["claim"]
            or data["claim"] != row["claim"]
            or transport["peer"] != data["requester"]
            or data.get("resume_after_execution")
        ):
            return False
        data["wait"] = {"peer": data["requester"], "chat": data["chat"], "since": time.time()}
        data["execution_question"] = {
            "job": row["job"],
            "revision": revision,
            "notification": "pending",
        }
        data.pop("pending", None)
        if not tx.save_plan(
            data, "needs_clarification", expected_revision=revision, allowed_from=("delegated",)
        ):
            return False
    # Reserve before sending. On a missing receipt never resend from the delivery loop.
    state = "unknown"
    try:
        sender.send(
            data["requester"],
            result(final) + "\n[任务:" + task[:8] + "]",
            "clarify-computer-" + task + "-r" + str(revision),
        )
        state = "sent"
    finally:
        with repository.edit(account, task) as tx:
            if tx.can_update(revision, ("needs_clarification",)):
                latest = json.loads(tx.plan()["data"])
                question = latest.get("execution_question", {})
                if question.get("job") == row["job"]:
                    question["notification"] = state
                    if state == "unknown":
                        latest["manual_review"] = True
                    tx.save_plan(latest)
    return True


def resume(tx, data, mid, body, peer, chat):
    if data["requester"] != peer or data["chat"] != chat or not tx.add_requirement(mid, body):
        return
    add_requirement(data, mid, body)
    data.pop("wait", None)
    data.pop("pending", None)
    data.pop("manual_review", None)
    data["step"] = 0
    data["resume_after_execution"] = False
    tx.save_plan(data, "resuming", allowed_from=("needs_clarification",))
    tx.update_task(state="running", content=data["goal"], claim=data["claim"])
