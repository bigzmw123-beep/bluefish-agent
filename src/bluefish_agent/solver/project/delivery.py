"""Produce a deterministic archive from exactly the snapshot that passed the tests."""

import io
import json
import zipfile
import os
import tempfile
from pathlib import Path
from ...assistant import artifacts_in, confined
from ...task_context import assess
from ...agent_core.artifact_checks import inspect_outputs
from .contract import clean, encode
from .testing import fingerprint

CLI = """import json, sys
from main import solve

if __name__=="__main__":
    print(json.dumps(solve(json.load(sys.stdin)), ensure_ascii=False, allow_nan=False))
"""

TESTS = """import json, math, unittest
from pathlib import Path
from main import solve

def same(a,b):
    if type(a) is int and type(b) is int:
        return a==b
    if type(a) in (float,int) and type(b) in (float,int):
        return math.isclose(a,b,rel_tol=1e-9,abs_tol=1e-10)
    if type(a)!=type(b):
        return False
    if isinstance(a,list):
        return len(a)==len(b) and all(same(x,y) for x,y in zip(a,b))
    if isinstance(a,dict):
        return a.keys()==b.keys() and all(same(a[k],b[k]) for k in a)
    return a==b

class ProjectTests(unittest.TestCase):
    def test_cases(self):
        cases=json.loads(Path(__file__).with_name("cases.json").read_text("utf-8"))
        extra=Path(__file__).with_name("holdout.json")
        if extra.exists():
            cases.extend(json.loads(extra.read_text("utf-8")))
        for i,item in enumerate(cases,1):
            with self.subTest(case=i):
                actual=json.loads(json.dumps(solve(item["input"]),allow_nan=False))
                self.assertTrue(same(actual,item["expected"]),(actual,item["expected"]))

if __name__=="__main__":
    unittest.main()
"""


def bundle(state, secrets):
    if not state["verified"] or state["verified"] != fingerprint(state):
        raise ValueError("测试后源码、镜像或用例发生变化")
    # SQLite checkpoints serialize sorted keys. Use the same order before and after restart.
    state = json.loads(encode(state))
    hidden = state.get("holdout", [])
    if state.get("review_required") and not hidden:
        raise ValueError("缺少独立验收结果")
    n = len(state["cases"]) + len(hidden)
    modules = "\n".join(f"- {name}  {purpose}" for name, purpose in state["modules"].items())
    readme = f"""# Python 工程

{state["description"]}

{modules}

## 使用与验证

入口为 main.solve(data)，接收可序列化为 JSON 的参数。示例见 cases.json。
审阅源码后在隔离的 Python 环境运行 python cli.py，从标准输入传入一个 JSON 值。
运行 python -m unittest test_project 可复验全部 {n} 个样例。
本次测试使用 Python 标准库，公开样例由{state["case_source"]}提供。独立验收样例共 {len(hidden)} 个。
"""
    report = dict(
        passed=n,
        total=n,
        public=len(state["cases"]),
        holdout=len(hidden),
        holdout_source=state.get("review_source", "") if hidden else "",
        attempts=state["runs"],
        case_source=state["case_source"],
        image=state["image"],
        snapshot=state["verified"],
        version=state.get("version", {}),
        code_index=state.get("index", {}),
    )
    files = state["files"] | {
        "README.md": readme,
        "cli.py": CLI,
        "test_project.py": TESTS,
        "cases.json": json.dumps(state["cases"], ensure_ascii=False, indent=2),
        "verification.json": json.dumps(report, ensure_ascii=False, indent=2),
    }
    if hidden:
        files["holdout.json"] = json.dumps(hidden, ensure_ascii=False, indent=2)
    clean(files, secrets)
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w") as archive:
        for name, text in sorted(files.items()):
            archive.writestr(zipfile.ZipInfo(name), text.encode())
    return memory.getvalue()


def deliver(root, job, state, secrets):
    raw = bundle(state, secrets)
    root = Path(root)
    workspace = confined(root, root / job["id"])
    workspace.mkdir(parents=True, exist_ok=True)
    out = confined(workspace, workspace / "outputs")
    out.mkdir(exist_ok=True)
    target = confined(out, out / "project.zip")
    if target.exists():
        if target.read_bytes() != raw:
            raise ValueError("已有交付物与验收版本不同，已停止覆盖")
    else:
        with tempfile.TemporaryDirectory(dir=out) as directory:
            tmp = Path(directory) / "project.zip"
            tmp.write_bytes(raw)
            os.replace(tmp, target)
    if target.read_bytes() != raw:
        raise ValueError("压缩包回读失败")
    files = artifacts_in(workspace, secrets)
    if len(files) != 1 or files[0]["name"] != "project.zip":
        raise ValueError("产物目录或压缩包检查失败")
    issues, _ = inspect_outputs(workspace, files, state["goal"])
    assessment = assess(workspace, files, {"completed": True}, state["acceptance"])
    if issues or not assessment["file_checks_passed"]:
        raise ValueError("压缩包未满足指定的交付要求")
    return files
