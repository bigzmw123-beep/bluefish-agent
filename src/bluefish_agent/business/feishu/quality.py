"""Validate before delivery and allow a single corrective revision."""

from ...agent_core.artifact_checks import inspect_outputs
from .task_store import add_requirement


def check_delivery(agent, account, task, data, job):
    problems, repairable = inspect_outputs(
        agent.core.conversations.workspaces / job["id"],
        job["artifacts"],
        data.get("goal", job.get("task", "")),
    )
    if not problems:
        return True
    detail = "、".join(problems)[:400]
    with agent.task_repository.edit(account, task) as tx:
        revision = data.get("revision", 0)
        if not tx.can_update(revision, ("delegated",)) or tx.execution()["job"] != job["id"]:
            return False
        data.setdefault("verification_failures", []).append(
            {"job": job["id"], "problems": problems}
        )
        if repairable and len(data["verification_failures"]) == 1:
            add_requirement(
                data,
                "verify-" + job["id"],
                "只修正上一版交付文件，不重复外部操作。重新交付全部成果。检查失败项为 " + detail,
            )
            data["step"] = 0
            data["pending"] = {"action": "computer"}
            data.pop("execution_goal", None)
            tx.save_plan(data, "resuming", expected_revision=revision)
            tx.update_task(claim=data["claim"], state="running")
            return False
        data.update(manual_review=True, error="独立验收未通过，需人工核对：" + detail)
        tx.save_plan(data, "needs_attention", expected_revision=revision)
    agent.inbox.sender.send(
        data["requester"],
        f"[任务:{task[:8]}] 文件验收未通过，已暂停交付，请核对。",
        "verify-" + job["id"],
    )
    return False
