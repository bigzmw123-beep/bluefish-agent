"""Deterministic row selection, projection and stable multi-column ordering."""

import json

from .files import (
    MAX_CELLS,
    MAX_COLUMNS,
    MAX_ROWS,
    _Formula,
    _extension,
    _number,
    _read,
    _table,
    write_table,
)


def source_rows(ctx, name, sheet):
    if name not in ctx.inputs:
        raise ValueError("仅可处理本次任务的原始附件")
    if _extension(name) != ".json":
        headers, rows = _table(ctx, name, sheet)
        return headers, rows
    data = json.loads(_read(ctx, name).decode("utf-8-sig"))
    if (
        not isinstance(data, list)
        or not data
        or len(data) > MAX_ROWS
        or not isinstance(data[0], dict)
    ):
        raise ValueError("JSON 须为非空对象数组，最多五万行")
    headers = list(data[0])
    if not headers or len(headers) > MAX_COLUMNS or (1 + len(data)) * len(headers) > MAX_CELLS:
        raise ValueError("JSON 表格超出限制")
    rows = []
    for item in data:
        if not isinstance(item, dict) or item.keys() != data[0].keys():
            raise ValueError("请提供字段一致的对象数组")
        rows.append([item[k] for k in headers])
    return headers, rows


def transform_table(ctx, name, output, columns, where=None, order=None, sheet=""):
    headers, rows = source_rows(ctx, name, sheet)
    where, order = where or [], order or []
    used = set(columns) | {rule["column"] for rule in where + order}
    if not used.issubset(headers):
        raise ValueError("找不到列，请先确认附件中的字段")
    indexes = {k: headers.index(k) for k in used}
    if any(isinstance(row[i], (_Formula, list, dict)) for row in rows for i in indexes.values()):
        raise ValueError("不支持嵌套数据或公式列")
    total = len(rows)
    for rule in where:
        i = indexes[rule["column"]]
        rows = [r for r in rows if str(r[i]) == rule["equals"]]
    # Stable sorts run from the least significant field to the primary key.
    for rule in reversed(order):
        i = indexes[rule["column"]]

        def key(row):
            if rule["type"] == "text":
                return str(row[i])
            value = _number(row[i])
            if value is None:
                raise ValueError("数字排序列包含空值或非数字，请先核对")
            return value

        rows.sort(key=key, reverse=rule["direction"] == "desc")
    result = write_table(ctx, output, columns, [[r[indexes[c]] for c in columns] for r in rows])
    return {**result, "source_rows": total}


def tools():
    text = {"type": "string", "minLength": 1}

    def conditions(**fields):
        return {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": fields,
                "required": list(fields),
                "additionalProperties": False,
            },
        }

    return [
        dict(
            name="transform_table",
            description="一次完成原始 CSV、XLSX 或 JSON 对象数组的全量筛选、排序、选列，直接写出 CSV 或 XLSX。where 条件同时满足，order 按优先级从高到低列出，金额按 number 排序。",
            parameters={
                "type": "object",
                "additionalProperties": False,
                "required": ["name", "output", "columns"],
                "properties": {
                    "name": text,
                    "output": text,
                    "sheet": {"type": "string"},
                    "columns": {
                        "type": "array",
                        "items": text,
                        "minItems": 1,
                        "maxItems": MAX_COLUMNS,
                        "uniqueItems": True,
                    },
                    "where": conditions(column=text, equals={"type": "string"}),
                    "order": conditions(
                        column=text,
                        type={"type": "string", "enum": ["number", "text"]},
                        direction={"type": "string", "enum": ["asc", "desc"]},
                    ),
                },
            },
            run=transform_table,
        )
    ]
