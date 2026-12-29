"""Computer delegation and material preparation; no contact API execution in DSH."""

from ...feishu_reader import ReadError
from .document_intents import cloud_edit_intent
from .file_delivery import prepare_file_delivery


def staged_attachments(data):
    """Keep original, scoped bytes. Text previews belong to search, never a duplicate input."""
    return {
        step.get("argument")
        for step in data.get("steps", [])
        if step.get("tool") in {"read_doc", "attachment_received"}
        and str(step.get("argument", "")).startswith("attachment:")
        and step.get("result", {}).get("input_id") in data.get("prepared_input_ids", [])
    }


def execute(ctx, account, task, data, action):
    kind = action["action"]
    if kind == "computer":
        if cloud_edit_intent(data.get("original_goal", data["goal"])):
            ctx.clarify(
                account,
                task,
                data,
                "请明确目标链接、正文块和参考链接；云文档编辑不能转交电脑执行器。",
            )
            return True
        if data.get("material_need"):
            ctx.clarify(account, task, data, "补料还没齐，需要对应资料或负责人。")
            return True
        if hasattr(ctx.tools, "resolve_person") and hasattr(ctx.tools, "owner_id"):
            prepare_file_delivery(ctx.tools, data)
            if data.get("file_recipient") and not ctx.save(account, task, "acting", data):
                return False
        documents = ctx.verified_documents(data, data.get("checked", []))
        staged = staged_attachments(data)
        urls = list(dict.fromkeys([d["url"] for d in documents] + sorted(staged)))
        if urls and not ctx.delivery_permissions(account, task, data, urls, action):
            return True
        if urls and ctx.execution_materials:
            additional = [d for d in documents if d["url"] not in staged]
            if additional:
                ctx.execution_materials.prepare_initial(account, task, data, additional)
            data["used_material_urls"] = list(
                dict.fromkeys(data.get("used_material_urls", []) + urls)
            )
            if not ctx.save(account, task, "acting", data):
                return False
        ctx.delegate(account, task, data)
        ctx.save(account, task, "delegated", data)
        return True
    raise ReadError("unsupported execution action")
