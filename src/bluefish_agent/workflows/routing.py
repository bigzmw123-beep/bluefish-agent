import re
from ..capabilities import REGISTRY


def specialist_for(data):
    if data.get("material_need"):
        return "research"
    if data.get("responsibility_discovery", {}).get("active"):
        return "collaboration"
    if data.get("steps") and data["steps"][-1].get("tool") == "colleague_reply":
        return "research"
    if data.get("specialist_revision") == data.get("revision", 0) and data.get("active_specialist"):
        return data["active_specialist"]
    goal = data["goal"]
    if (
        data["requester"].startswith("group:") and re.search(r"本群|群文件|公告|附件|群里", goal)
    ) or re.search(r"https://.*?/(?:wiki|docx)/", goal):
        return "research"
    if re.search(
        r"生成|编写|写.*(?:计划|报告|代码|文件|文档)|开发|实现|(?:word|docx|excel|ppt).*文件|统计.*(?:保存|生成)",
        goal,
        re.I,
    ):
        return "execution"
    return "research"


def role_for_action(kind, preferred=None):
    return REGISTRY.owner(kind, preferred)
