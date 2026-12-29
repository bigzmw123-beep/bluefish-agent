"""Render approved evidence only. The model cannot write or name unrelated files."""

import json
import re
from pathlib import Path

from ...agent_core.loop import Revise
from ..verification import OUTPUT_NAME, Evidence, verify


def check_names(ctx, goal, rules, names):
    if not names or len({n.casefold() for n in names}) != len(names):
        raise Revise("请选择一到三个不重名的交付文件")
    requested = set(OUTPUT_NAME.findall(goal)) | {rule["file"] for rule in rules}
    requested |= set(
        re.findall(
            r"(?<![A-Za-z0-9_.-])([A-Za-z0-9_-][\w.-]*\.(?:json|md|txt))\b", goal, re.IGNORECASE
        )
    )
    requested -= set(ctx.inputs)
    if requested - set(names):
        raise Revise("缺少明确指定的输出文件，请保留原文件名和扩展名")
    for name in names:
        if Path(name).suffix.lower() not in {".md", ".txt", ".json"}:
            raise Revise("协作交付只支持 Markdown、纯文本或 JSON")
        if name.casefold() in {x.casefold() for x in ctx.inputs}:
            raise Revise("不能覆盖输入文件")
        if (
            name not in {"summary.json", "report.md", "report.txt"}
            and name not in goal
            and name not in requested
        ):
            raise Revise("请使用用户指定文件名或默认文件名")
        try:
            ctx.output(name)
        except ValueError:
            raise Revise("请使用安全的单个文件名，result.json 是系统保留名") from None


def scalar(value):
    return json.dumps(value, ensure_ascii=False).strip('"')


def line(label, stats):
    return (
        f"    {scalar(label)}  ·  {stats['count']} 条  ·  合计 {stats['sum']}  ·  "
        f"均值 {stats['mean']}  ·  最小 {stats['min']}  ·  最大 {stats['max']}"
    )


def render(report, name):
    if name.lower().endswith(".json"):
        return json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if "metrics" in report:
        lines = ["# 多表统计", "", "均值按所有原始记录计算。"]
        for index, metric in enumerate(report["metrics"], 1):
            lines.extend(["", f"## 指标 {index}", "", line(metric["label"], metric["overall"])])
            if metric["groups"]:
                lines.extend(["", "### 合并分组", ""])
                lines.extend(line(g["group"], g) for g in metric["groups"])
            lines.extend(["", "### 来源明细", ""])
            for part in metric["files"]:
                lines.append(line(part["name"] + " / " + part["column"], part))
                if part.get("group_by"):
                    lines.append(f"    按 {scalar(part['group_by'])} 分组")
                    lines.extend(line("  " + g["group"], g) for g in part["groups"])
    else:
        lines = ["# 资料摘录", "", "行号以提取出的正文为准。以下为资料原文。"]
        for i, source in enumerate(report["sources"], 1):
            lines.extend(["", f"## 来源 {i}", "", "    " + scalar(source["name"])])
            if source["sampled"]:
                lines.append("    已检索相关片段，未逐字审阅全文。")
            for item in source["items"]:
                lines.extend(["", f"第 {item['line']} 行起", ""])
                lines.extend("    " + q for q in item["quote"].splitlines())
    if name.lower().endswith(".txt"):
        lines = [x.lstrip("# ") if x.startswith("#") else x for x in lines]
    return "\n".join(lines) + "\n"


def summary(report):
    if "metrics" in report:
        metric = report["metrics"][0]
        total = metric["overall"]
        return (
            f"已核对 {len(metric['files'])} 份表格、{total['count']} 条记录，"
            f"{scalar(metric['label'])[:36]}合计 {total['sum']}。"
        )
    count = sum(len(source["items"]) for source in report["sources"])
    return f"已从 {len(report['sources'])} 份资料中摘录 {count} 条原文，附来源和行号。"


def deliver(ctx, registry, goal, rules, names, report, secrets, guard):
    check_names(ctx, goal, rules, names)
    content = {name: render(report, name) for name in names}
    for name, text in content.items():
        if any(k in text for k in secrets) or re.search(r"\bsk-[A-Za-z0-9_-]{16,}", text):
            raise ValueError("发现疑似凭据")
        if any(
            r["file"] == name and any(t not in text for t in r.get("contains", [])) for r in rules
        ):
            raise ValueError("不满足交付要求")
    written = {}
    for name, text in content.items():
        guard()
        args = {"name": name, "content": text}
        tool = registry.report_writer(name, text)
        target = ctx.output(name)
        if target.exists():
            # An already verified local artifact is immutable even after a process crash.
            from ..verification import digest

            saved = digest(target)
        else:
            saved = tool(ctx, **args)["sha256"]
        if target.read_bytes() != text.encode("utf-8"):
            raise ValueError("交付物回读不一致")
        written[name] = saved
    evidence = Evidence()
    evidence.read.update(ctx.inputs)
    artifacts, assessment = verify(ctx, goal, names, evidence, written, rules, secrets)
    assessment.update(
        semantic_verification="独立模型复核与原始材料校验",
        table_statistics=sum(len(m["files"]) for m in report.get("metrics", [])),
    )
    return artifacts, assessment, summary(report)
