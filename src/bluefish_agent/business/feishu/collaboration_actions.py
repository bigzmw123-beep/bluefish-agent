"""Platform collaboration bindings; specialist decisions live in agents/collaboration."""

from ...feishu_reader import ReadError


def execute(ctx, account, task, data, action):
    kind = action["action"]
    if kind == "clarify":
        if ctx.defer_responsibility(account, task, data, "unresolved_search"):
            return True
        question = action.get("question")
        if not isinstance(question, str) or not 1 <= len(question) <= 240:
            question = "需要哪个产品或版本？有链接也可以直接发我。"
        ctx.clarify(account, task, data, question)
        return True
    if kind == "ask":
        return ctx.colleague_inquiry.execute(account, task, data, action)
    if kind == "finish":
        return ctx.document_delivery.execute(account, task, data, action, ctx.execution_materials)
    raise ReadError("unsupported collaboration action")
