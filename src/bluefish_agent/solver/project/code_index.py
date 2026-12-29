"""Small project symbol map and bounded dependency-aware source selection."""

import ast
import json
import re


def build(files):
    result = {}
    for name, body in sorted(files.items()):
        symbols = []
        deps = set()
        try:
            tree = ast.parse(body)
            for item in ast.walk(tree):
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    symbols.append(item.name[:64])
                if isinstance(item, ast.ImportFrom) and item.module:
                    deps.add(item.module.split(".")[0] + ".py")
                if isinstance(item, ast.Import):
                    deps.update(x.name.split(".")[0] + ".py" for x in item.names)
        except (SyntaxError, ValueError, RecursionError):
            pass
        result[name] = dict(symbols=symbols[:16], imports=sorted(deps & files.keys()))
    return result


def tokens(text):
    values = set(re.findall(r"[a-zA-Z_][a-zA-Z_0-9]*", text.lower()))
    for word in re.findall(r"[\u4e00-\u9fff]+", text):
        values.update(word[i : i + 2] for i in range(len(word) - 1))
    return values


def relevant(state, index):
    files = state["files"]
    if state["stage"] == "plan":
        return {}
    if len(files) <= 2 or state["repairs"] >= 2 or state["errors"] >= 2:
        return files
    feedback = json.dumps(state["feedback"], ensure_ascii=False)
    goal = state["goal"]
    query = tokens(goal + " " + feedback)

    def score(name):
        text = name + " " + state["modules"].get(name, "") + " " + " ".join(index[name]["symbols"])
        return (
            100 * (name in feedback)
            + 50 * (name in goal)
            + len(query & tokens(text)) * 3
            + len(query & tokens(files[name][:3000]))
            + (name == "main.py")
        )

    ranked = sorted(files, key=lambda k: (-score(k), k))
    main = ranked[0]
    deps = set(index[main]["imports"])
    deps.update(k for k in index if main in index[k]["imports"])
    second = max(ranked[1:], key=lambda k: score(k) + 2 * (k in deps))
    selected = {main, second, *state.get("edit", []), *state.get("load_next", [])}
    if state["stage"] == "repair":
        selected.update(deps)
    return {k: files[k] for k in sorted(selected)}


def packet(state):
    data = {k: state[k] for k in ("stage", "goal", "files", "cases", "modules", "feedback")}
    if state.get("iteration"):
        index = build(state["files"])
        data.update(
            index=index,
            files=relevant(state, index),
            previous_interface=state["interface"],
            previous_examples=state["regression"]["cases"][:3],
            learned=state.get("skills", []),
        )
        if state["stage"] != "plan":
            data["cases"] = state["cases"][-12:]
    if state.get("test_feedback") and isinstance(state["feedback"], str):
        data["last_test"] = state["test_feedback"]
    if state.get("diagnosis"):
        data["diagnosis"] = state["diagnosis"]
    if state.get("repair_plan"):
        data["repair_plan"] = state["repair_plan"]
    data.update(mode="project", missing=sorted(state["modules"].keys() - state["files"].keys()))
    return data


ADVICE = {
    "load": "检查模块名、导入方向与入口签名",
    "runtime": "验证边界输入和异常路径",
    "output": "逐项比对输出类型、精度与字段",
    "holdout": "加入不同规模与边界的交叉验证",
}


def learned(state):
    items = list(state.get("skills", []))
    diagnosis = state.get("diagnosis", {})
    category = diagnosis.get("category")
    if category in ADVICE and state["repairs"] and state["stage"] == "verified":
        item = {"check": ADVICE[category], "modules": state.get("repaired_modules", [])}
        if item not in items:
            items.append(item)
    return items[-4:]
