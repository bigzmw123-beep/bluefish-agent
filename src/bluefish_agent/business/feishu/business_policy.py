"""Feishu document, permission and contact workflow policy. No supervisor imports."""

from .document_intents import cloud_edit_intent
from ...workflows.routing import specialist_for


def prepare(ctx, account, task, data):
    if cloud_edit_intent(data.get("original_goal", data["goal"])) and not hasattr(
        ctx.tools, "editor"
    ):
        data["error"] = "unsupported_cloud_document_edit"
        data["manual_review"] = True
        ctx.report_blocked(
            account,
            task,
            data,
            "目前尚未接入云文档在线编辑，不能追加或修改正文；这次没有修改文档。",
        )
        return True
    if data.get("confirmed_candidate") and data.get("unverified_candidate", {}).get(
        "can_confirm_locator"
    ):
        url = data["unverified_candidate"]["url"]
        if ctx.delivery_permissions(account, task, data, [url], {"action": "finish"}):
            ctx.inbox.complete(
                task,
                data["claim"],
                "这是你确认的文档，目前正文没有实质内容：\n" + url,
                delivery_key="ta-" + task + "-r" + str(data.get("revision", 0)),
            )
            data["delivery_evidence"] = "requester_confirmed_locator_only"
            ctx.save(account, task, "completed", data)
        return True
    if data.get("pending_delivery"):
        if ctx.delivery_permissions(
            account, task, data, data.get("used_material_urls", []), {"action": "computer"}
        ):
            data.pop("pending_delivery", None)
            data.pop("pending", None)
            ctx.save(account, task, "delegated", data)
        return True
    discovery = data.get("responsibility_discovery", {})
    if discovery and discovery.get("revision") != data.get("revision", 0):
        discovery["active"] = False
    if (
        data["step"] >= ctx.limits.search_steps
        and not discovery.get("active")
        and not data.get("pending")
    ):
        if not ctx.defer_responsibility(account, task, data, "search_budget_exhausted"):
            ctx.clarify(
                account,
                task,
                data,
                ctx.responsibility_question(data)
                if discovery
                else "暂时没找到，能给个链接或负责人吗？",
            )
        return True
    return False


def choose(ctx, account, task, data):
    question = data.get("execution_question")
    if (
        question
        and data.get("revision", 0) > question["revision"]
        and not data.get("permission_wait")
        and not data.get("pending")
    ):
        data.pop("execution_question", None)
        data.pop("wait", None)
        data["active_specialist"] = "execution"
        data["new_model_decision"] = False
        return {"action": "computer"}
    discovery = data.get("responsibility_discovery", {})
    # Reuse a persisted decision after interruption; do not invent a new action.
    permission_wait = data.get("permission_wait", {})
    if discovery.get("active") and not data.get("pending"):
        action = ctx.responsibility.next(data)
        if action is None:
            ctx.clarify(account, task, data, ctx.responsibility_question(data))
            return None
    else:
        data["active_specialist"] = specialist_for(data)
        data["specialist_revision"] = data.get("revision", 0)
        data["new_model_decision"] = not bool(
            data.get("pending") or permission_wait.get("resume_action")
        )
        action = data.get("pending") or permission_wait.get("resume_action") or ctx.decide(data)
    return action


def question(ctx, data):
    question = ctx.responsibility.question(data)
    candidate = data.get("unverified_candidate", {})
    if candidate:
        question = "候选文档没有实质正文；" + question
        url = candidate.get("url", "")
        if (
            url
            and not url.startswith("attachment:")
            and ctx.tools.share_allowed(data["requester"], [url])
        ):
            question += "\n" + url
    return question
