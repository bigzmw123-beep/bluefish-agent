"""Conservative routing. Never widen an explicit file-only request to desktop actions."""

import re
from pathlib import Path

MARKER = "【自主协作】"
TABLES = {".csv", ".xlsx"}
DOCUMENTS = {".docx", ".txt", ".md", ".pdf"}
EXTERNAL = re.compile(
    r"上传|下载|发布|转发|发送给|发给(?:同事|他|她)|群聊|云文档|改写|删除|网盘|"
    r"查找联系人|申请|脚本|Python|DSH|Docker|容器执行|自研执行|代码|https?://|[a-z]:[\\/]",
    re.IGNORECASE,
)
ADVANCED = re.compile(
    r"筛选|过滤|只要|排除|去重|关联|匹配|排序|排名|前[一二三四五六七八九十\d]|"
    r"同比|环比|方差|中位|占比|百分比|精度|小数|保留|四舍五入|换算|相减|差额|"
    r"图表|透视|按月|按年|增长|分析原因|建议|趋势|工作表|sheet|"
    r"每个?文件一个|自定义|键名|字段名|格式如下|仅输出|只输出|写入|"
    r"不要|不用|不需要|禁止|只需|不合并|不汇总|\.csv\b|\.xlsx\b|\.docx\b|Excel|Word|表格文件",
    re.IGNORECASE,
)


def kind(inputs):
    formats = {Path(x["name"]).suffix.lower() for x in inputs}
    if formats and formats <= TABLES:
        return "tables"
    if formats and formats <= DOCUMENTS:
        return "excerpts"
    return ""


def eligible(goal, inputs):
    if EXTERNAL.search(goal):
        return False
    if MARKER in goal:
        return True  # The worker gives a specific clarification on missing or mixed inputs.
    if len(inputs) < 2 or "【" in goal or len(goal) > 220:
        return False
    request = goal
    for item in inputs:
        request = request.replace(item["name"], "")
    if ADVANCED.search(request) or not re.search(
        r"\.(?:json|md|txt)\b|Markdown|JSON|汇总报告|摘录报告", request, re.IGNORECASE
    ):
        return False
    if kind(inputs) == "tables":
        return bool(re.search(r"汇总|合并统计|合计|总额|求和|总和|平均值", request))
    return kind(inputs) == "excerpts" and bool(re.search(r"摘录|摘取原文|摘抄", request))
