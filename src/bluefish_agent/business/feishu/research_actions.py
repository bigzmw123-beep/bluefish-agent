"""Search/read/validation bindings shared by document and execution-material workflows."""

import re
from ...feishu_reader import ReadError, IdentityUnavailable
from .document_quality import body_quality, locator_goal


def execute(ctx, account, task, data, action):
    kind = action["action"]
    if kind in (
        "search_local",
        "search_docs",
        "search_messages",
        "search_cards",
        "read_doc",
    ) and not data.get("permission_wait"):
        argument = str(action.get("url") if kind == "read_doc" else action.get("query", ""))
        normalize = lambda value: re.sub(r"\s+", "", str(value)).casefold()
        repeats = sum(
            s.get("tool") == kind
            and s.get("revision", 0) == data.get("revision", 0)
            and normalize(s.get("argument", "")) == normalize(argument)
            for s in data["steps"]
        )
        if repeats >= ctx.limits.repeated_tool_calls:
            if ctx.defer_responsibility(account, task, data, "repeated_search"):
                return True
            ctx.clarify(
                account,
                task,
                data,
                "已有检索结果仍无法确认，不再重复查找。能补充具体内容或负责人吗？",
            )
            return True
    argument = str(
        action.get("url")
        if kind in ("read_doc", "read_blocks")
        else action.get("message_id", "")
        if kind == "group_file_input"
        else action.get("card_ref", "")
        if kind == "read_card"
        else action.get("query", "")
    )
    try:
        result = getattr(ctx.tools, kind)(argument, data)
    except ReadError as exc:
        if isinstance(exc, IdentityUnavailable):
            raise
        if kind != "read_doc" or not hasattr(ctx.tools, "permissions"):
            raise
        outcome = ctx.tools.permissions.needs_read(account, argument, data, exc)
        data["read_failure"] = {"url": argument, **outcome}
        if outcome["state"] == "waiting":
            ctx.wait_permission(account, task, data, argument, "read", action, outcome)
        else:
            data["error"] = "资料读取失败：" + outcome["category"]
            data["manual_review"] = True
            ctx.report_blocked(
                account,
                task,
                data,
                "这份资料暂时无法读取，任务已暂停核对。请检查文档权限或换一个可访问链接。",
            )
        return True
    data["steps"].append(
        {
            "tool": kind,
            "argument": argument,
            "result": result,
            "revision": data.get("revision", 0),
        }
    )
    if kind == "read_doc":
        quality = body_quality(result.get("content", ""))
        result["body_quality"] = quality
        if quality != "body":
            can_confirm = (
                not data.get("material_need")
                and not data.get("resume_execution")
                and locator_goal(data["goal"])
            )
            data["unverified_candidate"] = {
                "url": argument,
                "body_quality": quality,
                "can_confirm_locator": can_confirm,
            }
            data["step"] += 1
            data.pop("pending", None)
            question = (
                "候选文档正文目前只有标题，暂时无法核对。你指的是这份吗？"
                if quality == "title_only" and can_confirm
                else "候选文档目前没有实质正文，无法用于当前任务。能补充资料或负责人吗？"
            )
            if ctx.tools.share_allowed(data["requester"], [argument]) and not argument.startswith(
                "attachment:"
            ):
                question += "\n" + argument
            if ctx.defer_responsibility(account, task, data, "document_without_body"):
                return True
            ctx.clarify(account, task, data, question)
            return True
        data["checked"].append(argument)
        data.pop("permission_wait", None)
    if hasattr(ctx.tools, "materials") and data.get("material_request"):
        ctx.tools.materials.record(
            account,
            task,
            data["material_request"],
            "searching",
            {"tool": kind, "argument": argument, "result": result},
        )
    data["step"] += 1
    data.pop("pending", None)
    ctx.save(account, task, "searching", data)
    return True
