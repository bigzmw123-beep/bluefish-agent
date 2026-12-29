"""Replan from verified progress on every decision, without calling a model or tools."""

import re
from pathlib import Path

from .verification import OUTPUT_NAME

TABLE = {".xlsx", ".csv"}
COMPUTE = ("python_solve", "docker_python")
BUILTINS = {
    *COMPUTE,
    "read_file",
    "table_stats",
    "transform_table",
    "write_file",
    "write_table",
    "finish",
}
STATS = re.compile(
    r"统计|求和|合计|平均|均值|分组|最[大小]值|计数|总和|\b(?:sum|mean|count)\b", re.IGNORECASE
)
TRANSFORM = re.compile(r"筛选|过滤|排序|升序|降序|选列|提取列|保留|导出|转换|转为")
PROGRAM = re.compile(r"python|断言|算法|assert|docker|容器|标准库|pandas|numpy", re.IGNORECASE)
CALCULATE = re.compile(r"计算|求解|去重|中位数|方差|百分比|增长率|阶乘|\d\s*[-+*/×÷]\s*\d")


def _writer(target, goal):
    if target:
        return "write_table" if Path(target).suffix.lower() in TABLE else "write_file"
    if re.search(
        r"(?:生成|输出|转成|导出|保存为?).{0,24}(?:表格|excel|csv|xlsx)", goal, re.IGNORECASE
    ):
        return "write_table"
    return "write_file"


def _page(history, name):
    """Only trust the tool's numeric cursor. Never put document text in the plan."""
    for event in reversed(history):
        if "error" in event or event.get("name") != name:
            continue
        if event["tool"] != "read_file":
            break
        offset = event.get("result", {}).get("next_offset")
        return offset if type(offset) is int and offset > 0 else 0
    return None


def _rank(candidates, allowed, failed, required_writer):
    """Keep trusted extensions, hide inapplicable tools and pause a failed alternative."""
    candidates.extend(name for name in allowed if name not in BUILTINS)
    options = list(dict.fromkeys(name for name in candidates if name in allowed)) or list(allowed)
    if failed in options and len(options) > 1 and failed != required_writer:
        options.remove(failed)
        return options, [failed]
    return options, []


def plan(packet, schemas):
    """Return a short, advisory plan and a ranked subset of this job's allowed schemas.

    The registry and independent verifier stay authoritative. A failed tool rests for
    one turn when another applicable option is available. A sole reader or writer
    must remain usable so the model can correct its arguments.
    """
    allowed = {s["function"]["name"]: s for s in schemas}
    if not allowed:
        raise ValueError("缺少已授权工具")
    goal = packet["goal"]
    inputs = packet.get("inputs", [])
    for name in inputs:
        goal = goal.replace(name, " ")
    written = packet.get("written", [])
    pending = [n for n in inputs if n not in packet.get("already_read", [])]
    history = packet.get("observations", [])
    last = history[-1] if history else {}
    failed = last.get("tool") if "error" in last else None
    success = {e["tool"] for e in history if "result" in e and "error" not in e}
    targets = [rule["file"] for rule in packet.get("requirements", [])]
    targets.extend(OUTPUT_NAME.findall(goal))
    missing = [name for name in targets if name not in written]
    writer = _writer(next(iter(missing or targets), None), goal)
    writers = [_writer(name, goal) for name in missing or targets] or [
        writer,
        "write_file",
        "write_table",
    ]

    tables = [name for name in inputs if Path(name).suffix.lower() in TABLE]
    stats = STATS.search(goal) or (tables and "汇总" in goal)
    program = PROGRAM.search(goal)
    transform = (
        "transform_table" in allowed
        and TRANSFORM.search(goal)
        and writer == "write_table"
        and len(inputs) == 1
        and not program
    )
    compute = [name for name in COMPUTE if name in allowed]
    if re.search(r"docker|容器|标准库|import\s+\w+", goal, re.IGNORECASE):
        compute.reverse()
    combine = len(tables) > 1 and (stats or "合并" in goal)
    needs_math = (
        program or combine or ("table_stats" not in success and (stats or CALCULATE.search(goal)))
    )
    calculate = compute if needs_math and not success.intersection(COMPUTE) else []
    check = "read_file" in allowed and re.search(r"回读|重读|复读|重新读取|读取输出", goal)
    tail = (["read_file"] if check else []) + ["finish"]
    source = None
    future = []
    if pending:
        phase = "read"
        source = pending[0]
        candidates = ["read_file"]
        if source in tables:
            candidates.insert(0 if stats else 1, "table_stats")
        if transform:
            candidates.insert(0, "transform_table")
    elif not written and calculate:
        phase, candidates, future = "compute", [*calculate], [writer, *tail]
        if stats and tables and not program and "table_stats" not in success:
            source = tables[0]
            candidates.insert(0, "table_stats")
        # Reading a complete file again cannot repair a Python exception.
        if inputs and failed not in COMPUTE:
            candidates.append("read_file")
    elif not written or missing or failed == "finish":
        phase, candidates, future = "write", [*writers], tail
        if transform:
            source = inputs[0]
            candidates.insert(0, "transform_table")
        if inputs or written:
            candidates.append("read_file")
        if stats and tables:
            candidates.append("table_stats")
        if needs_math:
            candidates.extend(compute)
        elif not inputs:
            candidates.append("python_solve")
    else:
        if check and packet.get("steps_left", 2) > 1:
            source = next((name for name in written if _page(history, name) != 0), None)
        if source:
            phase, candidates, future = "check", ["read_file", "finish", *writers], ["finish"]
        else:
            phase, candidates = "finish", ["finish", "read_file", *writers]

    options, paused = _rank(candidates, allowed, failed, None if transform else writer)
    hint = {"phase": "repair" if failed else phase, "next": options[0]}
    if paused:
        hint["backoff"] = paused
    if pending:
        preferred = "table_stats" if stats and "table_stats" in allowed else "read_file"
        future = [preferred if name in tables else "read_file" for name in pending[1:]]
        if options[0] != "transform_table":
            if program or combine or "table_stats" not in [options[0], *future]:
                future.extend(calculate[:1])
            future.append(writer)
        future.extend(tail)
    hint["remaining"] = [name for name in future if name in allowed]
    if source and options[0] in {"read_file", "table_stats", "transform_table"}:
        hint["source"] = source
        if options[0] == "read_file" and (offset := _page(history, source)):
            hint["offset"] = offset
    return hint, [allowed[name] for name in options]
