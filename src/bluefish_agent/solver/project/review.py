"""Blind acceptance and bounded repair guidance. Never expose holdout data to the author."""

import hashlib
import json

from ..decisions import decide
from . import contract, testing


def distinct(public, hidden):
    for i, row in enumerate(hidden):
        if any(testing.equal(row["input"], other["input"]) for other in public + hidden[:i]):
            raise ValueError("独立用例与已有输入重复")


async def reference_checks(worker, job, packet, proposals):
    """Compute in a separate sandbox before freezing anything. No candidate code or private cases."""
    reply = await decide(
        worker,
        job,
        "review",
        packet,
        "reference_solver",
        "仅依据接口和公开样例，写一个独立的单文件 Python 参考算法。定义 solve(data) 接收并返回 JSON 值。仅使用标准库和内存计算，禁止读写文件、联网、运行命令或打印。不要硬编码样例。",
        {"source": {"type": "string", "minLength": 1, "maxLength": 12000}},
    )
    contract.clean(reply, worker.secrets)
    files = {"main.py": reply["source"]}
    public = await testing.check(worker, job, files, packet["examples"])
    if public["failures"]:
        raise ValueError("参考算法未通过公开验收")
    checked = await testing.check(worker, job, files, proposals)
    rejected = {row.get("case") for row in checked["failures"]}
    agreed = [case for i, case in enumerate(proposals, 1) if i not in rejected]
    if len(agreed) != checked["passed"]:
        raise ValueError("参考算法无法复核全部候选")
    return contract.generated_cases(agreed)


async def generate(worker, job, state):
    # Only the interface and public examples are visible. Recompute in a fresh
    # request without any of the reviewer's expected outputs.
    packet = dict(goal=state["goal"], interface=state["description"], examples=state["cases"])
    field = {"type": "string", "minLength": 1, "maxLength": 6000}
    reply = await decide(
        worker,
        job,
        "review",
        packet,
        "design_checks",
        '新增 6 个不同于公开样例的合法用例，cases_json 为 [{"input":...,"expected":...}] 的 JSON 字符串。',
        {"cases_json": field},
    )
    raw = json.loads(reply["cases_json"])
    contract.clean(raw, worker.secrets)
    if not isinstance(raw, list):
        raise ValueError("独立候选应为数组")
    proposals = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"input", "expected"}:
            continue
        prior = state.get("regression", {})
        known = state["cases"] + proposals + prior.get("cases", []) + prior.get("holdout", [])
        if any(testing.equal(item["input"], row["input"]) for row in known):
            continue
        proposals.append(item)
        if len(proposals) == 6:
            break
    contract.cases(proposals)
    if worker.adaptive:
        return await reference_checks(worker, job, packet, proposals)
    packet["inputs"] = [row["input"] for row in proposals]
    reply = await decide(
        worker,
        job,
        "review",
        packet,
        "recompute",
        "返回与 inputs 等长的 JSON 数组字符串，按顺序包含每项的预期输出原值，不附加字段或解释。",
        {"outputs_json": field},
    )
    values = json.loads(reply["outputs_json"])
    contract.clean(values, worker.secrets)
    if not isinstance(values, list) or len(values) != len(proposals):
        raise ValueError("复算结果数量不一致")
    agreed = [row for row, value in zip(proposals, values) if testing.equal(row["expected"], value)]
    return contract.generated_cases(agreed)


def strategy(state, failures, blind):
    if blind:
        category = "holdout"
        hint = "公开样例通过，独立用例失败。逐条核对需求中的边界、类型、分支条件和舍入规则。"
    else:
        text = json.dumps(failures, ensure_ascii=False)
        if any(
            name in text
            for name in (
                "SyntaxError",
                "IndentationError",
                "ImportError",
                "ModuleNotFoundError",
                "加载模块",
            )
        ):
            category = "load"
            hint = "先检查语法、模块名、导入关系和 solve 入口。"
        elif "Error" in text:
            category = "runtime"
            hint = "根据异常位置检查参数类型与空值处理，修复根因。"
        else:
            category = "output"
            hint = "逐步推演失败样例，检查计算和返回结构。"
    signature = hashlib.sha256(contract.encode([category, failures])).hexdigest()
    seen = state.setdefault("failure_counts", {})
    seen[signature] = seen.get(signature, 0) + 1
    count = seen[signature]
    if count >= 2:
        hint = "相同故障再次出现。换一种计算方法重写相关逻辑，避免局部重复修改。" + hint
    state["diagnosis"] = dict(category=category, occurrences=count, strategy=hint)
    return signature


def source_id(files):
    return hashlib.sha256(contract.encode(files)).hexdigest()
