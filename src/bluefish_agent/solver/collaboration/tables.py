"""One scoped statistics tool per source/metric, then deterministic weighted reductions."""

import math
from decimal import Decimal, localcontext
from fractions import Fraction

from ...agent_core.loop import Clarify, Node, Revise
from ..files import _Formula, _json_number, _number, _office, _read, _table


def inspect(ctx, name):
    if name.lower().endswith(".xlsx"):
        from openpyxl import load_workbook

        book = load_workbook(_office(_read(ctx, name)), read_only=True, keep_links=False)
        try:
            if len(book.worksheets) != 1:
                raise Clarify("请把需要统计的工作表单独保存为一份附件，避免遗漏其他页")
        finally:
            book.close()
    headers, rows = _table(ctx, name, "")
    if not rows:
        raise Clarify("有表格只有表头，请补充数据行")
    return {"columns": headers, "rows": len(rows)}


def nodes(metrics, sources):
    if not metrics or len(metrics) * (len(sources) + 1) > 12:
        raise Revise("按同一业务指标合并多个来源，每轮最多两个指标")
    if len({m["label"] for m in metrics}) != len(metrics):
        raise Revise("每个指标标签须唯一")
    steps = []
    for i, metric in enumerate(metrics, 1):
        bindings = metric["bindings"]
        if sorted(b["source"] for b in bindings) != sorted(sources):
            raise Revise("每个指标都必须对每一份原始附件绑定一次")
        if len({bool(b["group_by"]) for b in bindings}) != 1:
            raise Revise("同一指标的所有来源须按同一维度分组或均不分组")
        parents = []
        for binding in sorted(bindings, key=lambda b: b["source"]):
            key = f"m{i}_{binding['source']}"
            steps.append(Node(key, "statistics", binding))
            parents.append(key)
        steps.append(Node(f"merge_{i}", "reduce", {"label": metric["label"]}, tuple(parents)))
    return steps


def statistics(tool, ctx, item, binding):
    name, column, group = item["name"], binding["column"], binding["group_by"]
    if column not in item["columns"] or group and (group == column or group not in item["columns"]):
        raise Revise("指标列或分组列不匹配，请对照对应附件的列名")
    result = tool(ctx, name=name, column=column, group_by=group)
    if result["invalid_rows"]:
        raise Revise(
            f"数值列中存在 {result['invalid_rows']} 个空值或非数值，请核对列名或请用户补齐"
        )
    if result.get("groups") and any(not x["group"].strip() for x in result["groups"]):
        raise Clarify("分组列存在空白，请补齐或明确空白行的处理方式")
    return result


def totals(parts):
    with localcontext() as precision:
        precision.prec = 180
        count = sum(p["count"] for p in parts)
        if not count:
            raise Clarify("没有可用于统计的数据行")
        total = sum(Decimal(str(p["sum"])) for p in parts)
        return {
            "count": count,
            "sum": _json_number(total),
            "mean": _json_number(total / count),
            "min": min(p["min"] for p in parts),
            "max": max(p["max"] for p in parts),
        }


def merge(label, inputs):
    files = [inputs[k] for k in sorted(inputs)]
    groups = {}
    for part in files:
        for entry in part.get("groups", []):
            groups.setdefault(entry["group"], []).append(entry)
    return {
        "label": label,
        "files": files,
        "overall": totals(files),
        "groups": [dict(group=k, **totals(groups[k])) for k in sorted(groups)],
    }


def check_values(actual, values):
    """Independent recomputation with rational numbers, including the global weighted mean."""
    if not values or type(actual.get("count")) is not int or actual["count"] != len(values):
        raise Revise("复算发现记录数不一致")
    total = sum(values)
    checks = {"sum": total, "mean": total / len(values), "min": min(values), "max": max(values)}
    for key, expected in checks.items():
        value = actual.get(key)
        if type(value) not in (int, float) or (
            value != expected
            if expected.denominator == 1
            else not math.isclose(value, float(expected), rel_tol=1e-15, abs_tol=0)
        ):
            raise Revise("独立逐行复算与执行结果不一致")


def check_groups(actual, expected):
    if len(actual) != len(expected) or {g["group"] for g in actual} != expected.keys():
        raise Revise("分组范围不完整")
    for item in actual:
        check_values(item, expected[item["group"]])


def verify(ctx, sources, metrics, results):
    """Reopen the task's immutable sources. Never trust a worker's count or grouping."""
    output = []
    for i, metric in enumerate(metrics, 1):
        merged = results[f"merge_{i}"]
        combined, all_groups = [], {}
        bindings = sorted(metric["bindings"], key=lambda b: b["source"])
        if len(merged["files"]) != len(sources) or merged["label"] != metric["label"]:
            raise Revise("遗漏来源或指标名称错误")
        for binding, actual in zip(bindings, merged["files"], strict=True):
            name = sources[binding["source"]]["name"]
            column, group = binding["column"], binding["group_by"]
            if (
                actual["name"] != name
                or actual["column"] != column
                or actual.get("group_by", "") != group
                or actual != results[f"m{i}_{binding['source']}"]
            ):
                raise Revise("统计来源与计划不一致")
            headers, rows = _table(ctx, name, "")
            value_index = headers.index(column)
            group_index = headers.index(group) if group else None
            values, grouped = [], {}
            for row in rows:
                cell = row[value_index]
                amount = None if isinstance(cell, _Formula) else _number(cell)
                if amount is None:
                    raise Clarify("原表存在非数字或公式，请提供完整数值列")
                exact = Fraction(amount)
                values.append(exact)
                if group:
                    key = row[group_index]
                    if isinstance(key, _Formula) or key is None or not str(key).strip():
                        raise Clarify("分组列含公式或空值，请提供实际值")
                    grouped.setdefault(str(key), []).append(exact)
                    all_groups.setdefault(str(key), []).append(exact)
            if actual["invalid_rows"] or actual["row_count"] != len(rows):
                raise Revise("原始行数与统计行数不一致")
            check_values(actual, values)
            check_groups(actual.get("groups", []), grouped)
            combined.extend(values)
        check_values(merged["overall"], combined)
        check_groups(merged["groups"], all_groups)
        output.append(merged)
    return {"metrics": output}
