"""Task-local Python symbol index and dependency ranking."""

import ast
import re
from pathlib import PurePosixPath

from ..project.code_index import tokens
from .snapshot import RepoError


def is_test(path):
    name = PurePosixPath(path)
    return (
        name.stem.startswith("test_")
        or name.stem.endswith("_test")
        or bool({"tests", "test"} & set(name.parts))
    )


def suites(goal, files):
    available = sorted(k for k in files if PurePosixPath(k).name.startswith("test_"))
    selected = list(
        dict.fromkeys(
            re.findall(r"(?<![\w./\\-])(?:[a-zA-Z_][\w-]*/)*test_[\w-]+\.py\b", goal, re.ASCII)
        )
    )
    if len(re.findall(r"test_[\w-]+\.py\b", goal, re.ASCII)) and not selected:
        raise RepoError("请指定仓库内的相对测试路径，使用正斜线")
    if any(k not in available for k in selected):
        raise RepoError("指定的验收文件不在授权快照中")
    if not selected and len(available) > 12:
        raise RepoError("请在任务中写明验收路径，例如 tests/test_orders.py")
    if not available or len(selected) > 12:
        raise RepoError("需要 1 到 12 份 test_ 开头的 unittest 测试")
    return selected or available


def symbols(text):
    names = set()
    imports = set()
    try:
        tree = ast.parse(text.lstrip("\ufeff"))
    except (SyntaxError, ValueError, RecursionError):
        return names, imports
    for node in ast.walk(tree):
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, (ast.ImportFrom, ast.Import)):
            if getattr(node, "module", None):
                imports.add(node.module.split(".")[-1])
            imports.update(x.name.split(".")[-1] for x in node.names)
    return names, imports


def select(files, goal, tests, details):
    query = tokens(goal + " " + details)
    links = set()
    for test in tests:
        links.update(symbols(files[test])[1])
    ranked = []
    for path, text in files.items():
        if is_test(path) or not text or len(text) > 26000:
            continue
        stem = PurePosixPath(path).stem
        names, imports = symbols(text)
        score = (
            100 * (path in goal or path in details)
            + 35 * (stem in links)
            + 10 * (stem.lower() in query)
            + 5 * len(names & links)
            + 3 * len(tokens(" ".join(names)) & query)
            + min(4, len(imports & links))
        )
        if score >= 5:
            ranked.append((-score, path))
    chosen = {}
    size = 0
    for _, name in sorted(ranked):
        if len(chosen) == 5:
            break
        if size + len(files[name]) <= 30000:
            chosen[name] = files[name]
            size += len(files[name])
    if not chosen:
        raise RepoError("未定位到可编辑模块，请在任务中注明源码相对路径")
    return chosen
