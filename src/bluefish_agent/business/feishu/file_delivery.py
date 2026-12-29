"""Explicit owner instructions can deliver newly generated files to one verified colleague."""

import re
from ...feishu_reader import ReadError


def prepare_file_delivery(tools, data):
    goal = data["goal"]
    saved = data.get("file_recipient")
    if saved and saved.get("goal") != goal:
        raise ReadError("文件交付要求已变更，请重新明确收件人")
    match = re.match(
        r"^(?:请帮我|帮我|麻烦|请)?给([^，。,\n]{1,20}?)(?:发送|发)((?:一个|一份|个|份)?(?:word|docx|pdf|ppt|excel|文件|文档|报告|表格).*)$",
        goal.strip(),
        re.IGNORECASE | re.DOTALL,
    )
    if not match or match[1] in ("我", "自己", "本人"):
        return
    if data["requester"] != tools.owner_id():
        raise ReadError("向其他同事发送新文件需要账号本人明确交办")
    if data.get("checked") or data.get("used_material_urls"):
        raise ReadError("该文件使用了已有资料，向其他同事交付前需单独核对分享范围")
    name = match[1].strip()
    peer, chat = tools.resolve_person(name)
    data["file_recipient"] = {"peer": peer, "chat": chat, "name": name, "goal": goal}
    data["execution_goal"] = (
        "生成"
        + match[2]
        + "\n只生成并读取校验任务文件；不要调用飞书或发送消息，文件发送由主控负责。"
    )
