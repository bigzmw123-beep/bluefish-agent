"""Offline, deterministic checks with synthesized inputs. No production database access."""

import asyncio
import tempfile
import time
from pathlib import Path
from ..assistant import JobStore
from ..solver.routing import select
from ..solver.project.versions import merge
from ..supervisor.graph import validate, dispatch


def routes():
    for topic in ("成绩", "订单", "库存", "工时"):
        for goal, expected, attachment, spec in (
            (f"写一个三模块 Python {topic}工具，输入整数列表，返回总和", "project", False, {}),
            (f"写一个两模块 Python {topic}工具，输入数组，上传到云文档", "dsh", False, {}),
            (f"写一个 Python {topic}小工具，输入列表", "review", False, {}),
            (f"汇总{topic}，输出总计.xlsx", "solver", True, {}),
            (f"【DSH】汇总{topic}，输出总计.xlsx", "dsh", True, {}),
            (f"汇总{topic}，生成总计.csv", "dsh", True, {"parent_id": "prior"}),
            (f"汇总{topic}，生成总计.csv", "dsh", True, {"origin": "goal"}),
            (f"调研{topic}管理系统", "dsh", False, {}),
            (f"【容器执行】计算{topic}并保存为 total.json", "solver", False, {}),
            (f"从{topic}中筛选前五名，导出排名.csv", "solver", True, {}),
            (f"帮我开发{topic}数据库管理后台", "dsh", False, {}),
            (f"【工程执行】{topic}统计", "project", False, {}),
            (f"【工程迭代 0123456789abcdef】增加{topic}排序", "project", False, {}),
            (f"读取{topic}，统计平均数，生成报告", "dsh", True, {"workflow_kind": "research"}),
            (f"【自研执行】计算{topic}合计", "solver", False, {}),
        ):
            yield goal, expected, attachment, spec


async def graph_case(i):
    nodes = []
    for n in range(2 + i % 4):
        deps = [str(j) for j in range(n) if (i + 3 * n + j) % 5 < 3]
        nodes.append(
            dict(id=str(n), role="research" if n % 2 else "execution", goal="核对数据", deps=deps)
        )
    seen = set()

    async def evaluate(node, prior):
        if not set(node["deps"]) <= seen or set(prior) != set(node["deps"]):
            raise ValueError()
        await asyncio.sleep(0)
        seen.add(node["id"])
        return 1 + sum(prior.values())

    result = await dispatch(validate(nodes), evaluate, limit=i % 3 + 1)
    expected = {}
    for node in nodes:
        expected[node["id"]] = 1 + sum(expected[k] for k in node["deps"])
    return result == expected


def queue_case(store, i):
    scope = "synthetic" + str(i)

    def submit():
        return store.create(scope, "same", "测试任务" + str(i), schedule={"priority": i % 3})

    job = submit()
    key = job["id"]
    if submit()["id"] != key:
        return False
    if i % 4 == 0:
        store.cancel(key, scope)
        return store.claim() is None and store.get(key, scope)["state"] == "cancelled"
    if store.claim()["id"] != key or store.claim():
        return False
    if i % 4 == 1:
        store.recover()
        return store.get(key, scope)["state"] == "interrupted" and not store.claim()
    if i % 4 == 2:
        store.cancel(key, scope)
    store.finish(key, "completed", "ok")
    return not store.finish(key, "completed") and store.get(key, scope)["state"] == (
        "cancelled" if i % 4 == 2 else "completed"
    )


def regression_case(i):
    old = dict(input=[i], expected=i)
    hidden = dict(input=[i + 1], expected=i + 1)
    state = dict(
        iteration=True,
        regression=dict(cases=[old], holdout=[hidden]),
        cases=[dict(input=[i + 2], expected=i + 2)],
        holdout=[dict(input=[i + 3], expected=i + 3)],
    )
    if i % 4 == 1:
        state["cases"].append(dict(input=[i], expected=-1))
    if i % 4 == 2:
        state["holdout"].append(old)
    if i % 4 == 3:
        state["cases"].append(hidden)
    try:
        merge(state)
    except ValueError:
        return i % 4 != 0 and not state.get("merged")
    return i % 4 == 0 and state["cases"][0] == old and state["holdout"][0] == hidden


async def run():
    report = []
    with tempfile.TemporaryDirectory() as tmp:
        store = JobStore(Path(tmp))
        for name, items in (
            ("执行器路由", list(routes())),
            ("依赖调度", range(20)),
            ("队列恢复与去重", range(20)),
            ("版本回归保护", range(20)),
        ):
            start = time.monotonic()
            failures = []
            for i, item in enumerate(items):
                try:
                    if name == "执行器路由":
                        goal, expected, attachment, spec = item
                        ok = (
                            select(goal, spec, [{"name": "input.csv"}] if attachment else [])[0]
                            == expected
                        )
                    elif name == "依赖调度":
                        ok = await graph_case(i)
                    elif name == "队列恢复与去重":
                        ok = queue_case(store, i)
                    else:
                        ok = regression_case(i)
                except Exception:
                    ok = False
                if not ok:
                    failures.append(i + 1)
            report.append(
                dict(
                    name=name,
                    total=len(items),
                    passed=len(items) - len(failures),
                    failures=failures,
                    ms=round((time.monotonic() - start) * 1000),
                )
            )
    return dict(groups=report, time=time.time())


if __name__ == "__main__":
    import json

    result = asyncio.run(run())
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(int(any(g["failures"] for g in result["groups"])))
