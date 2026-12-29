"""The sandbox receives sources and inputs. Only the host sees the expected outputs."""

import hashlib
import json
import math
from ..docker_tool import _isolated
from ..registry import ToolContext
from .contract import encode, module_name

_RUNNER = r"""
import sys,json,contextlib,traceback
request=json.load(sys.stdin.buffer)
def diagnostic(exc):
    frames=[(f.filename.rsplit("/",1)[-1],f.lineno) for f in traceback.extract_tb(exc.__traceback__) if f.filename.startswith('/work/')]
    return {"error":type(exc).__name__, "at":frames[-3:], "line":getattr(exc,'lineno',None), "detail":str(exc)[:160]}
results=[]
with contextlib.redirect_stdout(sys.stderr):
    try:
        for name,body in request["files"].items():
            with open(name,"x",encoding="utf8") as f:
                f.write(body)
        sys.path.insert(0,"/work")
        from main import solve
        for item in request["inputs"]:
            try:
                actual=json.loads(json.dumps(solve(item),allow_nan=False))
                results.append({"actual":actual})
            except BaseException as exc:
                results.append(diagnostic(exc))
    except BaseException as exc:
        results=[diagnostic(exc)]
sys.stdout.buffer.write(json.dumps({"result":results,"tests_passed":0},allow_nan=False).encode())
"""


def fingerprint(state):
    parts = [state["files"], state["cases"], state["image"]]
    if state.get("holdout"):
        parts.append(state["holdout"])
    return hashlib.sha256(encode(parts)).hexdigest()


def equal(a, b):
    if type(a) in (int, float) and type(b) in (int, float):
        if isinstance(a, int) and isinstance(b, int):
            return a == b
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-10)
    if type(a) != type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    return a == b


async def check(worker, job, files, cases):
    """Bound each Docker request and preserve case numbers across batches."""
    passed = 0
    for offset in range(0, len(cases), 12):
        worker.ensure_running(job)
        part = await worker.run_container(
            run,
            ToolContext({}, worker.root),
            job,
            {
                "state": {"files": files, "cases": cases[offset : offset + 12]},
                "config": worker.docker,
            },
        )
        passed += part["passed"]
        if part["failures"]:
            for failure in part["failures"]:
                if isinstance(failure, dict) and "case" in failure:
                    failure["case"] += offset
            return {"passed": passed, "failures": part["failures"]}
    return {"passed": passed, "failures": []}


def run(ctx, *, state, config):
    for name in state["files"]:
        module_name(name)
    payload = encode({"files": state["files"], "inputs": [c["input"] for c in state["cases"]]})
    response = _isolated(ctx, config, payload, _RUNNER, project=True)
    output = response["result"]
    expected = state["cases"]
    if not isinstance(output, list) or len(output) != len(expected):
        return {
            "passed": 0,
            "failures": [{"error": "加载模块失败或结果数量不符", "detail": str(output)[:360]}],
        }
    failures = []
    for i, (row, case) in enumerate(zip(output, expected)):
        if (
            not isinstance(row, dict)
            or set(row) != {"actual"}
            or not equal(row["actual"], case["expected"])
        ):
            failures.append({"case": i + 1, "observed": json.dumps(row, ensure_ascii=False)[:420]})
    return {"passed": len(expected) - len(failures), "failures": failures[:4]}
