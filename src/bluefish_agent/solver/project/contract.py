"""Strict project protocol: a bounded set of modules and immutable input/output cases."""

import json
import re
import sys
from pathlib import Path

from ...assistant import confined
from ...agent_core.checkpoints import encode as encode
from ...task_context import input_items
from ..registry import Registry, RESERVED
from ..verification import digest

TEXT = {"type": "string", "minLength": 1, "maxLength": 240}
NAME = {"type": "string", "pattern": r"^[a-z][a-z0-9_]{0,39}\.py$"}


def obj(**fields):
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


def array(item, minimum=1):
    return {"type": "array", "items": item, "minItems": minimum, "maxItems": 6}


def contract(stage, provided, iteration=False):
    if stage == "plan":
        fields = dict(modules=array(obj(name=NAME, purpose=TEXT), 2), description=TEXT)
        if iteration:
            fields["edit"] = {
                **array(NAME),
                "uniqueItems": True,
                "description": "本次预计需改动或新增的模块，按依赖选择。系统据此加载源码。",
            }
        if not provided:
            fields["cases_json"] = {
                "type": "string",
                "maxLength": 6000,
                "description": '3至12个不同输入的测试，含边界条件。示例 [{"input":[1,2],"expected":3},...]，传 JSON 字符串。',
            }
        name = "plan_project"
        params = obj(**fields)
        description = "声明 2 至 6 个同目录 Python 模块，包含 main.py，保留已有源码模块。说明输入输出及验收样例。"
    else:
        name = "write_modules"
        description = "写入一个或多个完整源码文件，只能用已声明的名称。修复时保留正确文件。"
        params = obj(
            files=array(
                obj(name=NAME, source={"type": "string", "minLength": 1, "maxLength": 12000})
            )
        )
    registry = Registry([dict(name=name, description=description, parameters=params, run=None)])
    return registry, registry.schemas[:1]


def module_name(name):
    stem = Path(name).stem
    if (
        not re.fullmatch(NAME["pattern"], name)
        or RESERVED.match(name)
        or stem in sys.stdlib_module_names
        or stem in {"cli", "test_project", "sitecustomize", "usercustomize"}
        or stem.startswith("test_")
    ):
        raise ValueError("使用非标准库、非保留的简单小写模块名")
    return name


def cases(value):
    if not isinstance(value, list) or not 3 <= len(value) <= 12 or len(encode(value)) > 6000:
        raise ValueError("验收集须有 3 至 12 项，最多 6000 字节")
    if any(not isinstance(c, dict) or set(c) != {"input", "expected"} for c in value):
        raise ValueError("每项只含 input 和 expected")
    if len({encode(c["input"]) for c in value}) != len(value):
        raise ValueError("验收输入不能重复")
    return value


def generated_cases(value):
    tests = cases(value)
    if any(
        isinstance(c["expected"], str)
        and re.fullmatch(
            r"(?:raises?\s+)?(?:[A-Za-z]+Error|Exception)(?::.*)?", c["expected"].strip(), re.I
        )
        for c in tests
    ):
        raise ValueError("只支持合法输入和明确的 JSON 返回值，请删除预期抛异常的用例")
    return tests


def clean(value, secrets):
    raw = encode(value)
    if any(secret and secret.encode() in raw for secret in secrets) or re.search(
        rb"\bsk-[A-Za-z0-9_-]{16,}", raw
    ):
        raise ValueError("工程内容含疑似密钥，已停止处理")


def inputs(store, job, spec, secrets):
    root = store.directory / "inputs"
    files = {}
    frozen = []
    hidden = []
    for item in input_items(store, job["scope"], spec.get("input_ids", [])):
        name = item["name"]
        path = confined(root, root / item["id"] / name)
        if path.stat().st_size > 12000 or digest(path) != item["sha256"]:
            raise ValueError("附件已变化或超过 12000 字节")
        text = path.read_text("utf-8-sig")
        if name == "cases.json" and not frozen:
            frozen = cases(json.loads(text))
        elif name == "holdout.json" and not hidden:
            hidden = cases(json.loads(text))
        elif name.endswith(".py") and name not in files:
            files[module_name(name)] = text
        else:
            raise ValueError("仅接受 cases.json、holdout.json 和不重名的 Python 源码")
    clean([files, frozen, hidden], secrets)
    return files, frozen, hidden


def apply(state, args, secrets):
    clean(args, secrets)
    if state["stage"] == "plan":
        modules = {module_name(x["name"]): x["purpose"] for x in args["modules"]}
        if (
            len(modules) != len(args["modules"])
            or "main.py" not in modules
            or not set(state["files"]) <= modules.keys()
        ):
            raise ValueError("模块名需唯一，包含 main.py 及已有模块")
        if state.get("iteration") and not set(args["edit"]) <= modules.keys():
            raise ValueError("只可选择计划内的模块")
        tests = state["cases"] or generated_cases(json.loads(args["cases_json"]))
        clean(tests, secrets)
        if state.get("iteration"):
            state["edit"] = args["edit"]
        state.update(modules=modules, description=args["description"], cases=tests)
    else:
        changes = {entry["name"]: entry["source"] for entry in args["files"]}
        if len(changes) != len(args["files"]) or not changes.keys() <= state["modules"].keys():
            raise ValueError("仅可写入计划内不重名的模块")
        files = state["files"] | changes
        if files == state["files"] or len(encode(files)) > 48000:
            raise ValueError("需提供实际改动且源码总大小不超过 48000 字节")
        state.update(files=files)
    state["stage"] = "test" if state["modules"].keys() == state["files"].keys() else "write"
    state["feedback"] = ""
