"""Verify the declared deliverables independently of the model's completion claim."""

import hashlib
import math
import json
import re
from pathlib import Path

from ..agent_core.artifact_checks import inspect_outputs
from ..assistant import artifacts_in
from ..task_context import assess

OUTPUT_NAME = re.compile(
    r"(?:生成|另存为|保存为|输出为?|写入文件|另写|创建|写入|导出为?)\s*[\x60「“]?"
    r"([\w-][\w.-]*\.(?:json|csv|md|txt|xlsx|docx))(?=$|[^\w.])",
    re.I,
)


class Evidence:
    """Count complete source reads and retain exact, unambiguous table facts."""

    def __init__(self):
        self.read = set()
        self.offsets = {}
        self.stats = {}

    def observe(self, name, args, result):
        source = args["name"]
        key = (source, args.get("sheet", ""))
        if name == "table_stats":
            self.stats[key + (result["column"],)] = result
            self.read.add(source)
            return
        start = args.get("offset", 0)
        end = self.offsets.get(key, 0)
        if start > end:
            raise ValueError(f"漏读资料，请从 offset={end} 继续")
        stop = start + len(result["rows"] if "rows" in result else result["text"])
        self.offsets[key] = max(stop, end)
        if result.get("next_offset") is None:
            self.read.add(source)

    def before_write(self, ctx):
        missing = set(ctx.inputs) - self.read
        if missing:
            offsets = {name: self.offsets.get((name, ""), 0) for name in sorted(missing)}
            raise ValueError(f"尚未读完附件，请按 offset 继续或用 table_stats 统计整列 {offsets}")

    def check_json(self, path, goal):
        # Only compare explicitly column-qualified fields on single-source totals.
        if len(self.stats) != 1 or re.search(
            r"舍入|保留|取整|近似|精度|百分比|筛选|过滤|分组", goal
        ):
            return
        result = next(iter(self.stats.values()))
        if result.get("group_by"):
            return
        obj = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(obj, dict):
            return
        for metric in ("sum", "mean", "min", "max"):
            key = result["column"] + "_" + metric
            if key in obj and result[metric] is not None:
                if type(obj[key]) not in (int, float) or not math.isclose(
                    obj[key], result[metric], rel_tol=1e-12
                ):
                    raise ValueError(f"{key} 与整列统计不一致，请回查数值和类型")


def verify(ctx, goal, files, evidence, written, rules, secrets):
    evidence.before_write(ctx)
    if not files or any(name not in written for name in files):
        raise ValueError("只可提交本轮工具已写好的文件")
    specified = set(OUTPUT_NAME.findall(goal))
    if specified - set(files):
        raise ValueError("缺少指定文件 " + ", ".join(sorted(specified - set(files))))
    root = ctx.outputs.parent
    allowed = {a["name"]: a for a in artifacts_in(root, secrets)}
    artifacts = []
    for name in files:
        item = allowed.get(name)
        if not item or item["sha256"] != written[name]:
            raise ValueError("文件缺失、被修改或未通过交付安全检查")
        if Path(name).suffix.lower() in {".xlsx", ".docx"}:
            check_office(ctx.output(name))
        if Path(name).suffix.lower() == ".json":
            evidence.check_json(ctx.output(name), goal)
        artifacts.append(item)
    issues, ok = inspect_outputs(root, artifacts, goal)
    if issues or not ok:
        raise ValueError("、".join(issues) or "产物检查失败")
    assessment = assess(root, artifacts, {"completed": True}, rules)
    if not assessment["file_checks_passed"]:
        raise ValueError("交付物未满足验收文件或内容要求")
    assessment["source_files_checked"] = len(evidence.read)
    assessment["table_statistics"] = len(evidence.stats)
    return artifacts, assessment


def check_office(path):
    if path.suffix.lower() == ".docx":
        from docx import Document

        doc = Document(path)
        if not any(p.text.strip() for p in doc.paragraphs) and not doc.tables:
            raise ValueError("Word 正文为空")
    else:
        from openpyxl import load_workbook

        workbook = load_workbook(path, read_only=True, keep_links=False)
        try:
            if not any(value is not None for row in workbook.active.values for value in row):
                raise ValueError("工作表为空")
        finally:
            workbook.close()


def digest(path):
    if not path.is_file() or path.stat().st_size > 10 * 1024 * 1024:
        raise ValueError("文件缺失或过大")
    return hashlib.sha256(path.read_bytes()).hexdigest()
