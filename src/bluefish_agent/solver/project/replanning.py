"""Bounded repair decisions. Only vocabulary from this module crosses projects."""

import json
from collections import Counter

from ...agent_core.model import InvalidDecision
from ..decisions import decide
from . import code_index, contract

METHODS = {
    "interface": "对齐入口、导入和返回结构",
    "boundary": "逐项检查临界值、空输入和分支条件",
    "state": "按事件顺序核对状态变化与重复输入",
    "algorithm": "重新推导算法与不变量",
    "rewrite": "保留对外接口，替换失败实现",
}


def experience(worker, job, category):
    with worker.store.db() as db:
        rows = db.execute(
            """SELECT t.text FROM task_timeline t
            JOIN jobs j ON j.id=t.job JOIN project_runs r ON r.job=j.id
            WHERE j.scope=? AND r.scope=j.scope AND r.channel=? AND r.busy=0
            AND j.state='completed' AND j.id<>? AND t.kind='project_verified'
            ORDER BY t.id DESC LIMIT 100""",
            (job["scope"], worker.metrics.channel, job["id"]),
        ).fetchall()
    counts = Counter()
    for row in rows:
        try:
            fix = json.loads(row[0]).get("fix") or {}
            method = fix.get("strategy")
            if fix.get("category") == category and method in METHODS:
                counts[method] += 1
        except (AttributeError, TypeError, ValueError):
            continue
    return [{"strategy": k, "check": METHODS[k], "verified": n} for k, n in counts.most_common(3)]


def verified_fix(state):
    plan = state.get("repair_plan")
    if not plan or not state.get("repairs") or state.get("restore"):
        return None
    return {"category": state["diagnosis"]["category"], "strategy": plan["strategy"]}


async def plan(worker, job, state):
    category = state["diagnosis"]["category"]
    history = experience(worker, job, category)
    previous = state.get("repair_plan", {})
    options = list(METHODS)
    if (state["diagnosis"]["occurrences"] > 1 or state["errors"]) and previous.get(
        "strategy"
    ) in options:
        options.remove(previous["strategy"])
    modules = sorted(state["modules"])
    packet = code_index.packet(state)
    packet.update(experience=history, methods=METHODS, index=code_index.build(state["files"]))
    fallback = False
    try:
        result = await decide(
            worker,
            job,
            "replan",
            packet,
            "plan_fix",
            "根据失败结果规划修复。targets 按修改顺序排列，reason 说明原因，check 说明需要保留和验证的行为。",
            {
                "strategy": {"type": "string", "enum": options},
                "targets": {
                    **contract.array({"type": "string", "enum": modules}),
                    "uniqueItems": True,
                },
                "reason": contract.TEXT,
                "check": contract.TEXT,
            },
        )
        contract.clean(result, worker.secrets)
    except (InvalidDecision, ValueError):
        fallback = True
        default = {"load": "interface", "holdout": "boundary", "runtime": "state"}.get(
            category, "algorithm"
        )
        method = default if default in options else "rewrite"
        result = {
            "strategy": method,
            "targets": modules,
            "reason": METHODS[method],
            "check": code_index.ADVICE[category],
        }
    state.update(repair_plan=result, load_next=result["targets"], stage="repair")
    worker.store.trace(
        job["id"],
        "project_replan",
        json.dumps(
            {
                "category": category,
                "strategy": result["strategy"],
                "targets": len(result["targets"]),
                "fallback": fallback,
                "experience": sum(x["verified"] for x in history),
            }
        ),
    )
