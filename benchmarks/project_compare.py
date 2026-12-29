"""Paid local comparison. No production account, channel or external delivery."""

import argparse
import asyncio
import hashlib
import json
import os
import sys
import time
import tomllib
import zipfile
from pathlib import Path

from bluefish_agent.assistant import DshWorker, JobStore, confined
from bluefish_agent.solver import http_executor
from bluefish_agent.solver.container_policy import installed
from bluefish_agent.solver.docker_tool import _isolated
from bluefish_agent.solver.project.testing import run
from bluefish_agent.task_context import save_input

GOAL = """请修复附件中的两模块 Python 工程，保持 main.py 和 logic.py 两个模块的划分。main.solve(data) 接收已解析的 JSON 值并返回 JSON 值，实际调用 logic 模块。只使用标准库和内存计算，不联网、不安装依赖。按 cases.json 原始样例运行测试，补充边界验证。最终交付 project.zip，压缩包根目录包含这两个源码文件、cases.json 和可用 unittest 运行的 test_project.py。"""
ENTRY = "from logic import compute\ndef solve(data):\n    return compute(data)\n"
TASKS = {
    "intervals": (
        "输入若干整数区间 [start,end]（start<=end），返回合并列表。忽略零长度区间。按起点升序，重叠或端点相接都要合并，不可缩短被包含的区间。允许负数、重复和乱序。",
        """def compute(data):
    out=[]
    for a,b in sorted(data):
        if out and a < out[-1][1]:
            out[-1][1]=b
        else:
            out.append([a,b])
    return out
""",
        [
            ([], []),
            ([[1, 2], [2, 3]], [[1, 3]]),
            ([[2, 3], [1, 8]], [[1, 8]]),
            ([[4, 4]], []),
            ([[-3, 0], [0, 1]], [[-3, 1]]),
            ([[1, 3], [3, 3], [3, 7]], [[1, 7]]),
            ([[4, 6], [1, 2]], [[1, 2], [4, 6]]),
            ([[1, 9], [3, 3], [4, 7], [9, 10]], [[1, 10]]),
            ([[5, 7], [5, 7]], [[5, 7]]),
            ([[-2, -2], [0, 0]], []),
            ([[0, 1], [4, 6], [1, 4]], [[0, 6]]),
            ([[7, 9], [1, 5], [2, 3], [5, 6]], [[1, 6], [7, 9]]),
        ],
    ),
    "stock": (
        "输入按到达顺序排列的交易列表，每条为 [字符串流水号,整数变动量]。库存初始为 0。每个流水号只处理首次，重复静默忽略，即使首次被拒绝。导致负库存的交易拒绝且不改变库存。返回 [最终库存,按发生顺序排列的被拒流水号列表]。",
        """def compute(data):
    total=0
    rejected=[]
    seen=set()
    for key,n in data:
        if key in seen:continue
        if total+n<=0:
            rejected.append(key)
        else:
            total+=n
            seen.add(key)
    return [total, rejected]
""",
        [
            ([], [0, []]),
            ([["a", 3], ["b", -3]], [0, []]),
            ([["a", -1], ["a", 9]], [0, ["a"]]),
            ([["z", 0]], [0, []]),
            ([["1", 5], ["1", 2]], [5, []]),
            ([["1", -2], ["2", -2]], [0, ["1", "2"]]),
            ([["x", 1], ["y", -5], ["z", 2]], [3, ["y"]]),
            ([["x", -1], ["a", 1], ["x", -1]], [1, ["x"]]),
            ([["a", 0], ["a", 3]], [0, []]),
            ([["A", 3], ["a", -1]], [2, []]),
            ([["z", -2], ["a", -2], ["z", 5]], [0, ["z", "a"]]),
            ([["a", 10], ["b", -10], ["c", -1]], [0, ["c"]]),
        ],
    ),
    "freight": (
        "输入 [重量克,订单金额分,是否偏远布尔值]，前两项非负整数。返回整数运费分。零重量一律零。非零重量首千克 800，超过部分每开始 500 克加 150，订单满 10000 分免首重费，偏远另加 300（不减免）。",
        """def compute(data):
    grams,amount,remote=data
    return (0 if amount>10000 else 800)+max(grams-1000,0)//500*150+(300 if remote else 0)
""",
        [
            ([0, 0, True], 0),
            ([1000, 10000, False], 0),
            ([1001, 0, False], 950),
            ([1500, 12000, True], 450),
            ([1, 9999, False], 800),
            ([1501, 10000, True], 600),
            ([999, 10001, True], 300),
            ([1999, 9999, True], 1400),
            ([2000, 0, False], 1100),
            ([0, 10000, True], 0),
            ([2501, 10001, False], 600),
            ([1000, 0, True], 1100),
        ],
    ),
}


def fixtures(name):
    desc, source, values = TASKS[name]
    cases = [{"input": x, "expected": y} for x, y in values]
    return (
        GOAL + desc,
        {"main.py": ENTRY, "logic.py": source, "cases.json": json.dumps(cases[:4])},
        cases,
    )


UNIT_RUNNER = """
import sys,json,unittest,io,contextlib
for name,text in json.load(sys.stdin.buffer).items():
    with open(name,'x',encoding='utf8') as dest:
        dest.write(text)
sys.path.insert(0,'/work')
with contextlib.redirect_stdout(sys.stderr):
    suite=unittest.defaultTestLoader.loadTestsFromName('test_project')
    outcome=unittest.TextTestRunner(stream=io.StringIO()).run(suite)
print(json.dumps(dict(result=outcome.wasSuccessful() and outcome.testsRun>len(outcome.skipped),tests_passed=0)))
"""


def verify(workspace, job, cases, config):
    if job["state"] != "completed":
        return {"status": job["state"]}
    try:
        archive = confined(workspace, workspace / "outputs/project.zip")
        with zipfile.ZipFile(archive) as z:
            if (
                len(z.namelist()) != len(set(z.namelist()))
                or sum(x.file_size for x in z.infolist()) > 500000
            ):
                return {"status": "invalid_zip"}
            files = {n: z.read(n).decode("utf-8-sig") for n in ("main.py", "logic.py")}
            if (
                json.loads(z.read("cases.json").decode("utf-8-sig")) != cases[:4]
                or not z.read("test_project.py").strip()
            ):
                return {"status": "invalid_test_files"}
            suite = {
                n: z.read(n).decode("utf-8-sig")
                for n in ("test_project.py", "cases.json", "holdout.json")
                if n in z.namelist()
            }
        passed = (
            _isolated(None, config, json.dumps(files | suite).encode(), UNIT_RUNNER, project=True)[
                "result"
            ]
            is True
        )
        scores = [
            run(None, state={"files": files, "cases": part}, config=config)["passed"]
            for part in (cases[:4], cases[4:])
        ]
        return {
            "status": "passed" if passed and scores == [4, 8] else "wrong",
            "unittest": passed,
            "public": scores[0],
            "extra": scores[1],
        }
    except (OSError, ValueError, KeyError, RuntimeError, zipfile.BadZipFile) as exc:
        return {"status": type(exc).__name__}


def metrics(engine, store, key):
    if engine == "dsh":
        from solver_compare import usage

        return usage("dsh", store, key)
    with store.db() as db:
        count, total, cached, generated = db.execute(
            """SELECT count(*),case when count(*)=count(total_tokens)
            then sum(total_tokens) end,case when count(*)=count(cached_tokens) then sum(cached_tokens) end,case when count(*)=count(completion_tokens) then sum(completion_tokens) end
            FROM model_requests WHERE parent=?""",
            (key,),
        ).fetchone()
        replans = db.execute(
            "SELECT count(*) FROM task_timeline WHERE job=? AND kind='project_replan'", (key,)
        ).fetchone()[0]
    return {
        "requests": count,
        "total_tokens": total,
        "cache_read": cached,
        "output_tokens": generated,
        "replans": replans,
    }


def totals(rows):
    result = {}
    for key in (
        "seconds",
        "requests",
        "public",
        "extra",
        "total_tokens",
        "cache_read",
        "output_tokens",
    ):
        values = [r.get(key) for r in rows]
        result[key] = None if None in values else round(sum(values), 3)
    if all(result[key] is not None for key in ("total_tokens", "cache_read", "output_tokens")):
        result["uncached_input"] = (
            result["total_tokens"] - result["cache_read"] - result["output_tokens"]
        )
        # Normalized workload only. No assumption about provider billing.
        result["weighted_tokens"] = result["uncached_input"] + 2 * result["output_tokens"]
    return result


async def bench(args):
    cfg = tomllib.loads(args.config.read_text("utf-8"))
    provider = next(x for x in cfg["api_providers"] if x["name"] == "DeepSeek")
    model = next(
        x["model_identifier"]
        for x in cfg["models"]
        if x.get("api_provider") == "DeepSeek" and "flash" in x["name"]
    )
    config = installed("local")
    if not config:
        raise RuntimeError("请配置 local 容器")
    root = args.root.resolve() / args.engine
    root.mkdir(parents=True, exist_ok=False)
    work = root / "work"
    store = JobStore(root / "jobs")
    if args.engine == "dsh":
        key = provider["api_key"]
        command = json.loads(args.app.read_text("utf-8"))["command"]
        worker = DshWorker(
            store,
            command,
            lambda: dict(os.environ, ELECTRON_RUN_AS_NODE="1", DEEPSEEK_API_KEY=key),
            work,
            args.patch.resolve(),
            timeout=300,
            secrets=[key],
        )
    else:
        worker = http_executor(store, work, provider, model, "local")
    digest = hashlib.sha256(
        json.dumps([GOAL, ENTRY, TASKS, config.image_id], sort_keys=True).encode()
    ).hexdigest()
    report = {
        "engine": args.engine,
        "fixture": digest,
        "model": model if args.engine != "dsh" else "headless default",
        "rows": [],
    }
    for name in TASKS:
        goal, files, cases = fixtures(name)
        ids = [save_input(store, "synthetic", n, body.encode())["id"] for n, body in files.items()]
        store.create(
            "synthetic",
            name,
            goal,
            input_ids=ids,
            acceptance=[{"file": "project.zip"}],
            project_id=name,
        )
        job = store.claim()
        start = time.monotonic()
        await worker.run_job(job, **({} if args.engine == "dsh" else {"engineering": True}))
        seconds = round(time.monotonic() - start, 3)
        final = store.get(job["id"], job["scope"])
        row = dict(
            task=name,
            seconds=seconds,
            **verify(work / job["id"], final, cases, config),
            **metrics(args.engine, store, job["id"]),
        )
        report["rows"].append(row)
        report["totals"] = totals(report["rows"])
        (root / "report.json").write_text(json.dumps(report, indent=2), "utf8")
        print(row, flush=True)
    return all(r["status"] == "passed" for r in report["rows"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=["dsh", "native"])
    for name in ("config", "app", "patch", "root"):
        parser.add_argument("--" + name, type=Path, required=name in ("root", "config"))
    options = parser.parse_args()
    if options.engine == "dsh" and not (options.app and options.patch):
        parser.error("dsh requires --app and --patch")
    sys.exit(0 if asyncio.run(bench(options)) else 1)
