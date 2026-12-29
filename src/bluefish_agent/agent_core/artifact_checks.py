"""Deterministic output checks. Never execute generated code."""

import ast
import csv
import hashlib
import io
import json
import re
import zipfile
from pathlib import Path


def csv_table(text):
    rows = csv.reader(io.StringIO(text), strict=True)
    header = next(rows, [])
    if not header or any(len(row) != len(header) for row in rows if row):
        raise ValueError("表格列数异常")


CHECKS = {".json": json.loads, ".py": ast.parse, ".csv": csv_table}


def inspect_outputs(root, artifacts, goal):
    root = Path(root).resolve()
    problems = []
    names = set()
    for item in artifacts:
        path = (root / item["relative_path"]).resolve()
        names.add(path.name)
        if (
            not path.is_relative_to(root)
            or not path.is_file()
            or path.stat().st_size > 10 * 1024 * 1024
        ):
            return ["文件路径或大小异常"], False
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != item["sha256"]:
            return ["文件校验值不一致"], False
        if not raw.strip():
            problems.append(path.name + " 文件为空")
            continue
        if path.name == "project.zip" and "【工程" in goal:
            try:
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    names.update(entry for entry in archive.namelist() if "/" not in entry)
            except zipfile.BadZipFile:
                problems.append("工程压缩包格式无效")
        check = CHECKS.get(path.suffix.lower())
        if check:
            try:
                check(raw.decode("utf-8-sig"))
            except (ValueError, SyntaxError, csv.Error, RecursionError):
                problems.append(path.name + " 格式无效")
    for name in re.findall(
        r"(?:生成|另存为|保存为|输出为|写入文件)\s*[\x60「“]?([a-zA-Z0-9_-][a-zA-Z0-9_.-]*\.(?:json|csv|py|md|txt))(?=$|[^\w.])",
        goal,
    ):
        if name not in names:
            problems.append("缺少指定文件 " + name)
    return problems, True
