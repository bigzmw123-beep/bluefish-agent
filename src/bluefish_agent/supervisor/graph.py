"""Bounded read-only DAG. External effects remain in the existing execution journal."""

import asyncio
import hashlib
import json
import re
import time


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def validate(nodes):
    if not isinstance(nodes, list) or not 2 <= len(nodes) <= 5:
        raise ValueError("invalid plan size")
    graph = {}
    for node in nodes:
        if not isinstance(node, dict) or set(node) != {"id", "role", "goal", "deps"}:
            raise ValueError("invalid node")
        key = node["id"]
        deps = node["deps"]
        if not isinstance(key, str) or not re.fullmatch("[a-zA-Z0-9_]{1,24}", key) or key in graph:
            raise ValueError("invalid node id")
        if (
            node["role"] not in ("research", "execution")
            or not isinstance(node["goal"], str)
            or not 1 <= len(node["goal"].strip()) <= 300
        ):
            raise ValueError("invalid role or goal")
        if (
            not isinstance(deps, list)
            or not all(isinstance(d, str) for d in deps)
            or len(set(deps)) != len(deps)
        ):
            raise ValueError("invalid dependencies")
        graph[key] = node
    return check_dependencies(graph)


def check_dependencies(graph):
    """All dependencies must be resolvable before the first node is started."""
    done = set()
    while len(done) < len(graph):
        ready = {k for k, n in graph.items() if k not in done and set(n["deps"]) <= done}
        if not ready:
            raise ValueError("cycle or missing dependency")
        done.update(ready)
    return graph


class Journal:
    def __init__(self, store, channel, job):
        self.store = store
        self.scope = (channel, job["scope"], job["id"])
        with store.db() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS plan_nodes(
            channel TEXT,scope TEXT,job TEXT,node TEXT,signature TEXT,role TEXT,deps TEXT,
            state TEXT,started REAL,finished REAL,result TEXT,error TEXT,
            PRIMARY KEY(channel,scope,job,node,signature))""")

    def guard(self):
        job = self.store.get(self.scope[2], self.scope[1])
        if job["cancel"] or job["state"] != "running":
            raise PlanStopped()

    async def call(self, key, role, deps, payload, operation, *, retain=True):
        self.guard()
        identity = (*self.scope, key, digest([role, payload]))
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT state,result FROM plan_nodes WHERE channel=? AND scope=? AND job=? AND node=? AND signature=?",
                identity,
            ).fetchone()
            if retain and row and row[0] == "done" and row[1] is not None:
                return json.loads(row[1])
            db.execute(
                "INSERT OR REPLACE INTO plan_nodes VALUES(?,?,?,?,?,?,?,'running',?,NULL,NULL,NULL)",
                (*identity, role, json.dumps(deps), time.time()),
            )
        try:
            result = await operation()
            self.guard()
            # Checkpointed workflows own their cache and only need timings here.
            raw = json.dumps(result, ensure_ascii=False) if retain else None
        except BaseException as exc:
            self.finish(
                identity,
                "cancelled" if isinstance(exc, (PlanStopped, asyncio.CancelledError)) else "failed",
                None,
                type(exc).__name__,
            )
            raise
        self.finish(identity, "done", raw, None)
        return result

    def finish(self, identity, state, raw, error):
        with self.store.db() as db:
            db.execute(
                "UPDATE plan_nodes SET state=?,finished=?,result=?,error=? WHERE channel=? AND scope=? AND job=? AND node=? AND signature=?",
                (state, time.time(), raw, error, *identity),
            )


class PlanStopped(Exception):
    pass


async def dispatch(graph, run, limit=3):
    results = {}
    running = {}
    try:
        while len(results) < len(graph):
            for key, node in graph.items():
                if len(running) >= limit:
                    break
                if (
                    key not in results
                    and key not in running
                    and all(d in results for d in node["deps"])
                ):
                    running[key] = asyncio.create_task(
                        run(node, {d: results[d] for d in node["deps"]})
                    )
            if not running:
                raise ValueError("blocked graph")
            done, _ = await asyncio.wait(running.values(), return_when=asyncio.FIRST_COMPLETED)
            for key, task in list(running.items()):
                if task in done:
                    results[key] = task.result()
                    del running[key]
        return {key: results[key] for key in graph}
    finally:
        for task in running.values():
            task.cancel()
        await asyncio.gather(*running.values(), return_exceptions=True)
