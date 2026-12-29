"""Trusted registration only. The model selects tools, never modules or paths."""

from dataclasses import dataclass
from collections.abc import Callable
from pathlib import Path
import json
import re

from ..assistant import confined

READABLE = {".txt", ".md", ".json", ".csv", ".docx", ".xlsx", ".pdf"}
WRITABLE = READABLE - {".pdf"}
RESERVED = re.compile(r"(?i)^(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³]) *(?:\.|$)")


@dataclass(frozen=True)
class ToolContext:
    inputs: dict[str, Path]
    outputs: Path
    cancelled: Callable[[], bool] | None = None

    def output(self, name):
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[\w-][\w .()（）-]{0,119}", name)
            or ".." in name
            or RESERVED.match(name)
            or name.casefold() == "result.json"
            or Path(name).suffix.lower() not in WRITABLE
        ):
            raise ValueError("请使用安全的单个文件名，保留名 result.json 不可用")
        return confined(self.outputs, self.outputs / name)


def finish_tool():
    return dict(
        name="finish",
        description="全部要求完成后提交实际写好的文件，简短概述结果，系统将独立检查。",
        parameters={
            "type": "object",
            "properties": {
                "summary": {"type": "string", "minLength": 1, "maxLength": 360},
                "files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "uniqueItems": True,
                    "minItems": 1,
                    "maxItems": 3,
                },
            },
            "required": ["summary", "files"],
            "additionalProperties": False,
        },
        run=None,
    )


class Registry:
    def __init__(self, tools):
        from jsonschema import Draft202012Validator

        self.schemas = []
        self.commands = {}
        for spec in [*tools, finish_tool()]:
            name = spec["name"]
            params = spec["parameters"]
            if not re.fullmatch(r"[a-z_][a-z0-9_]{0,63}", name) or name in self.commands:
                raise ValueError("工具名重复或非法")
            if params.get("type") != "object" or params.get("additionalProperties") is not False:
                raise ValueError("工具必须显式限定参数")
            Draft202012Validator.check_schema(params)
            self.commands[name] = (Draft202012Validator(params), spec["run"])
            self.schemas.append(
                {
                    "type": "function",
                    "function": {k: spec[k] for k in ("name", "description", "parameters")},
                }
            )

    def validate(self, name, args):
        if len(json.dumps(args, allow_nan=False, ensure_ascii=False)) > 32000:
            raise ValueError("参数过长")
        return self._validated(name, args)

    def report_writer(self, filename, content):
        """Trusted renderer only. Never advertised to the model or used for tool arguments."""
        from .files import MAX_TEXT

        if not isinstance(content, str) or not 0 < len(content) <= MAX_TEXT:
            raise ValueError("报告为空或超出文件长度限制")
        return self._validated("write_file", {"name": filename, "content": content})

    def _validated(self, name, args):
        if not isinstance(name, str) or name not in self.commands:
            raise ValueError("未注册的工具，请改用列表中的工具")
        validator, run = self.commands[name]
        error = next(validator.iter_errors(args), None)
        if error:
            field = ".".join(str(i)[:48] for i in error.path)
            required = validator.schema.get("required", [])
            raise ValueError(f"{name} 参数 {field} 不满足 {error.validator}，必填字段 {required}")
        return run


def for_task(tools, ctx, goal):
    """Filter trusted tools by input type, keeping explicitly requested computation available."""
    formats = {p.suffix.lower() for p in ctx.inputs.values()}
    omitted = set()
    if not formats.intersection({".csv", ".xlsx", ".json"}):
        omitted.add("transform_table")
    if not formats.intersection({".csv", ".xlsx"}):
        omitted.add("table_stats")
    if not ctx.inputs and not re.search(r"回读|核验|读取|检查", goal):
        omitted.add("read_file")
    if (
        formats.intersection({".csv", ".xlsx", ".json"})
        and re.search(r"筛选|过滤|排序|升序|降序|选列|提取列", goal)
        and not re.search(r"计算|统计|断言|合并|求和|平均|Python|算法|代码", goal, re.I)
    ):
        omitted.add("python_solve")
    return [tool for tool in tools if tool["name"] not in omitted]
