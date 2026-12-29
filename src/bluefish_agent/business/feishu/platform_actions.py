"""Deterministic cloud editing and group result delivery."""

from ...feishu_reader import ReadError, IdentityUnavailable
from .document_editor import EditingPermissionRequired


def execute(ctx, account, task, data, action):
    kind = action["action"]
    if kind == "finish_group":
        text = action.get("text", "")
        evidence = [
            s for s in data["steps"] if s.get("tool") in ("group_announcement", "group_files")
        ]
        if (
            not data["requester"].startswith("group:")
            or not evidence
            or not isinstance(text, str)
            or not text.strip()
            or len(text) > 1500
        ):
            raise ReadError("群结果没有已查询的资料依据")
        ctx.inbox.complete(
            task,
            data["claim"],
            text,
            delivery_key="ta-" + task + "-r" + str(data.get("revision", 0)),
        )
        ctx.save(account, task, "completed", data)
        return True
    if kind == "edit_block":
        if not hasattr(ctx.tools, "editor") or data["requester"] != ctx.tools.owner_id():
            ctx.clarify(
                account,
                task,
                data,
                "云文档编辑目前只接受账号本人明确交办，请本人指定目标链接和内容块。",
            )
            return True
        try:
            receipt = ctx.tools.editor.edit(account, task, data, action)
        except EditingPermissionRequired:
            permissions = ctx.tools.permissions
            subject = ctx.tools.owner_id()
            url = action["url"]
            outcome = permissions.operation(
                account,
                url,
                subject,
                "apply_edit",
                lambda: ctx.tools.resources.apply_edit(url),
            )
            if outcome["state"] == "submitted":
                ctx.wait_permission(
                    account,
                    task,
                    data,
                    url,
                    "edit",
                    action,
                    {"state": "waiting", "application_submitted": True},
                )
            else:
                data["error"] = "编辑权限申请失败或结果未知"
                data["manual_review"] = True
                ctx.report_blocked(
                    account,
                    task,
                    data,
                    "目前只有查看权限，编辑权限申请未能确认成功，文档没有修改。",
                )
            return True
        except IdentityUnavailable:
            raise
        except ReadError as exc:
            data["error"] = str(exc)
            data["manual_review"] = True
            ctx.report_blocked(account, task, data, str(exc))
            return True
        data["edit_receipt"] = receipt
        ctx.inbox.complete(
            task,
            data["claim"],
            "已更新指定内容块，并回读核对。\n" + receipt["url"],
            delivery_key="ta-" + task + "-r" + str(data.get("revision", 0)),
        )
        ctx.save(account, task, "completed", data)
        return True
    raise ReadError("unsupported platform action")
