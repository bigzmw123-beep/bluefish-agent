"""Compare workers using synthetic input attachments and an independent verifier.

From repository root, with src on PYTHONPATH:
  python benchmarks/solver_compare.py dsh --config ... --app ... --patch ...
  python benchmarks/solver_compare.py solver --config ...
  python benchmarks/solver_compare.py report
Only the first two commands use paid models. Run under a fresh --root for a new pair.
Install zstandard for DSH usage metrics. Missing counters are reported as null.
Timing covers run_job only, with one serial attempt per fixture and no channel delivery.
"""

import argparse
import asyncio
import csv
import hashlib
import io
import json
import os
import re
import sys
import time
import tomllib
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from bluefish_agent.assistant import DshWorker, JobStore, confined
from bluefish_agent.task_context import save_input


@dataclass(frozen=True)
class Case:
    name: str
    instruction: str
    source: str
    content: str
    output: str


CASES = (
    Case(
        "scores",
        "读取 scores.csv，统计 score 列。空值和非数字为无效行，负数和小数有效。生成 stats.json，仅含 data_rows（有效行数）、invalid_rows（无效行数）、score_sum（有效分数之和）、score_mean（有效分数的平均值），四项均为数字。",
        "scores.csv",
        "name,score\nA,12.5\nB,\nC,-2.5\nD,invalid\nE,16\nF,4\n",
        "stats.json",
    ),
    Case(
        "notice",
        "从 notice.txt 提取生效通知，仅保留项目、负责人、截止时间和交付物。生成 brief.md，用一个 Markdown 一级标题和四个列表项分别列出四项，保持原值，不要包含作废信息。",
        "notice.txt",
        "作废：苍松计划，赵言，2027-01-03 08:15，报价表。\n生效：项目为云帆计划，负责人是周宁，截止时间为2027-01-18 16:30，交付物为接口回归清单。\n",
        "brief.md",
    ),
    Case(
        "orders",
        "读取 orders.json，仅保留 status 为 paid 的订单。生成 paid.csv，首行 id,amount，两列依次为订单编号、金额，按金额从高到低排序，同金额按编号升序。不要附加说明行。",
        "orders.json",
        '[{"id":"C03","status":"paid","amount":17},{"id":"D05","status":"cancelled","amount":310},{"id":"A01","status":"paid","amount":17},{"id":"Z09","status":"paid","amount":100.25},{"id":"X02","status":"unpaid","amount":10}]',
        "paid.csv",
    ),
)
SUFFIX = "请实际回读核验，除执行器回执外只交付指定文件，使用 UTF-8，不访问网络或安装软件。"


def signature():
    raw = json.dumps([[asdict(c) for c in CASES], SUFFIX], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def verify_text(name, text):
    if name == "scores":
        values = json.loads(text)
        expected = {"data_rows": 4, "invalid_rows": 2, "score_sum": 30, "score_mean": 7.5}
        return values == expected and all(type(v) in (int, float) for v in values.values())
    if name == "notice":
        headings = re.findall(r"^#\s+.+$", text, re.MULTILINE)
        items = re.findall(r"^\s*(?:[-+*]|\d+[.)])\s+(.+)$", text, re.MULTILINE)
        expected = ("云帆计划", "周宁", "2027-01-18 16:30", "接口回归清单")
        return (
            len(headings) == 1
            and len(items) == 4
            and all(sum(value in line for line in items) == 1 for value in expected)
            and all(sum(value in line for value in expected) == 1 for line in items)
            and not any(v in text for v in ("苍松计划", "赵言", "2027-01-03", "报价表", "作废"))
        )
    if name == "orders":
        rows = list(csv.reader(io.StringIO(text), strict=True))
        return (
            len(rows) == 4
            and rows[0] == ["id", "amount"]
            and all(len(r) == 2 for r in rows)
            and [(row[0], Decimal(row[1])) for row in rows[1:]]
            == [("Z09", Decimal("100.25")), ("A01", Decimal(17)), ("C03", Decimal(17))]
        )
    raise ValueError("unknown case")


def verify(workspace, case, final):
    if final["state"] != "completed":
        return "worker_not_complete"
    if len(final["artifacts"]) != 1:
        return "artifact_count"
    file = final["artifacts"][0]
    try:
        path = confined(workspace, workspace / file["relative_path"])
        if path != (workspace / "outputs" / case.output).absolute():
            return "wrong_filename"
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != file["sha256"]:
            return "digest_mismatch"
        return "passed" if verify_text(case.name, raw.decode("utf-8-sig")) else "wrong_content"
    except (OSError, ValueError, csv.Error, InvalidOperation, KeyError):
        return "invalid_output"


def usage(engine, store, job):
    if engine == "dsh":
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        try:
            from examples.inspect_dsh import inspect

            profile = next((r for r in inspect(store.directory) if r["job"] == job), None)
            if profile:
                tokens = None if profile["unknown_usage"] else profile["usage"].get("totalTokens")
                return {
                    "requests": profile["steps"],
                    "total_tokens": tokens,
                    "cache_read": profile["usage"].get("cacheReadTokens"),
                    "output_tokens": profile["usage"].get("outputTokens")
                    if tokens is not None
                    else None,
                }
        except (ImportError, OSError, ValueError):
            pass
        finally:
            sys.path.pop(0)
        return {"requests": None, "total_tokens": None, "cache_read": None}
    with store.db() as db:
        attempts, total, cached = db.execute(
            """SELECT count(*), CASE WHEN count(*)=count(total_tokens) THEN sum(total_tokens) END,
        CASE WHEN count(*)=count(cached_tokens) THEN sum(cached_tokens) END
        FROM model_requests WHERE parent=? AND source='solver_http'""",
            (job,),
        ).fetchone()
    return {"requests": attempts, "total_tokens": total, "cache_read": cached}


async def run(args):
    config = tomllib.loads(args.config.read_text("utf-8"))
    provider = next(p for p in config["api_providers"] if p["name"] == "DeepSeek")
    root = args.root.resolve() / args.engine
    root.mkdir(parents=True, exist_ok=False)
    store = JobStore(root / "jobs")
    workspaces = root / "workspaces"
    if args.engine == "dsh":
        command = json.loads(args.app.read_text("utf-8"))["command"]
        key = provider["api_key"]
        worker = DshWorker(
            store,
            command,
            lambda: dict(os.environ, ELECTRON_RUN_AS_NODE="1", DEEPSEEK_API_KEY=key),
            workspaces,
            args.patch.resolve(),
            timeout=240,
            secrets=[key],
        )
        model = "DSH headless default"
    else:
        from bluefish_agent.solver import http_executor

        model = next(
            m["model_identifier"]
            for m in config["models"]
            if m.get("api_provider") == "DeepSeek" and "flash" in m.get("name", "")
        )
        worker = http_executor(store, workspaces, provider, model, channel="benchmark")
    report = {"engine": args.engine, "model": model, "fixture_sha256": signature(), "cases": []}
    for case in CASES:
        item = save_input(store, "benchmark", case.source, case.content.encode())
        store.create(
            "benchmark",
            case.name,
            case.instruction + SUFFIX,
            input_ids=[item["id"]],
            acceptance=[{"file": case.output}],
        )
        job = store.claim()
        start = time.perf_counter()
        try:
            await worker.run_job(job)
        except (OSError, RuntimeError, ValueError) as exc:
            store.finish(job["id"], "failed", error=type(exc).__name__)
        seconds = round(time.perf_counter() - start, 3)
        final = store.get(job["id"], "benchmark")
        outcome = {
            "name": case.name,
            "job": job["id"],
            "seconds": seconds,
            "state": final["state"],
            "validation": verify(workspaces / job["id"], case, final),
            **usage(args.engine, store, job["id"]),
        }
        report["cases"].append(outcome)
        (root / "report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(json.dumps(outcome, ensure_ascii=False), flush=True)


def summarize(root):
    def total(rows, field):
        values = [row.get(field) for row in rows]
        return sum(values) if None not in values else None

    result = {}
    for name in ("dsh", "solver"):
        value = json.loads((root / name / "report.json").read_text("utf-8"))
        rows = value["cases"]
        if (
            value["engine"] != name
            or value["fixture_sha256"] != signature()
            or [r["name"] for r in rows] != [c.name for c in CASES]
        ):
            raise ValueError("Missing cases or fixture mismatch")
        result[name] = {
            "passed": sum(row["validation"] == "passed" for row in rows),
            "cases": len(rows),
            "seconds": round(sum(r["seconds"] for r in rows), 3),
            "requests": total(rows, "requests"),
            "tokens": total(rows, "total_tokens"),
            "cache_read": total(rows, "cache_read"),
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("engine", choices=["dsh", "solver", "report"])
    parser.add_argument("--root", type=Path, default=Path("artifacts/solver-compare"))
    parser.add_argument("--config", type=Path)
    parser.add_argument("--app", type=Path)
    parser.add_argument("--patch", type=Path)
    args = parser.parse_args()
    if args.engine == "report":
        print(json.dumps(summarize(args.root), indent=2))
    else:
        if not args.config or (args.engine == "dsh" and not (args.app and args.patch)):
            parser.error("Workers need --config and DSH additionally needs --app and --patch")
        asyncio.run(run(args))
