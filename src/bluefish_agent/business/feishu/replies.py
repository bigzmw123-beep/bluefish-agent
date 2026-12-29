"""Short outward messages; internal plans never become forwarded requests."""

import re


def subject(goal):
    value = re.split(r"[。！？\n；;]", goal.strip(), maxsplit=1)[0]
    value = re.split(r"[，,](?=先|找不到|没有|如果|然后|再|收到)", value, maxsplit=1)[0]
    value = re.sub(r"^(?:请|麻烦|帮我|帮忙|把|查找|寻找|找一下|找|给我找|发我)+", "", value)
    value = re.sub(r"(?:发给我|发我|给我|给我看看|给我一份)$", "", value).strip(" ，,：:")
    return value[:40] or "所需文档"


def inquiry(goal, task, followup=False):
    item = subject(goal)
    text = f"这份链接暂时没对上{item}，能确认一下吗？" if followup else f"方便发我{item}吗？"
    return text + "\n[任务:" + task[:8] + "]"


def result(final):
    success = final["state"] == "completed"
    raw = (final.get("summary") if success else final.get("error")) or (
        "已完成。" if success else "未能完成，请查看工作台。"
    )
    raw = re.sub(r"```[\s\S]*?```", "", raw)
    lines = [re.sub(r"^\s*[#>*\-\d.、]+\s*", "", line).strip() for line in raw.splitlines()]
    first = next((line for line in lines if line), "详情见工作台。")
    first = re.split(r"(?<=[。！？])", first, maxsplit=1)[0]
    if len(first) > 120:
        first = first[:116] + "…"
    if final["state"] == "needs_clarification":
        return first
    return first if success else "未完成：" + first.removeprefix("未完成：")
