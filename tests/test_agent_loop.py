"""Shared loop invariants, including real SQLite checkpoints and concurrent tasks."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from bluefish_agent.agent_core.checkpoints import Checkpoint
from bluefish_agent.agent_core.loop import AgentLoop, Clarify, Node, Revise, compile_graph
from bluefish_agent.assistant import JobStore
from bluefish_agent.solver.decisions import DecisionBudget, Exhausted
from bluefish_agent.supervisor.graph import PlanStopped


class Policy:
    def __init__(self):
        self.work = []
        self.seen = []
        self.started = set()
        self.ready = asyncio.Event()
        self.reviews = 0

    async def plan(self, previous, feedback):
        self.seen.append(feedback)
        return {"version": len(self.seen)}

    def nodes(self, plan):
        return [
            Node("a", "read", {"fixed": 1}),
            Node("b", "read", plan),
            Node("c", "reduce", {}, ("a", "b")),
            Node("d", "check", {}, ("c",)),
        ]

    async def act(self, node, parents):
        self.work.append(node.key)
        if set(parents) != set(node.deps):
            raise AssertionError("broader than declared dependency scope")
        if node.key in ("a", "b"):
            self.started.add(node.key)
            if len(self.started) == 2:
                self.ready.set()
            await asyncio.wait_for(self.ready.wait(), 3)
        return {"value": node.key}

    async def review(self, plan, results):
        self.reviews += 1
        return self.reviews > 1


class LoopTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = JobStore(Path(temp.name))
        self.store.create("owner", "key", "检查任务")
        self.job = self.store.claim()
        self.cp = Checkpoint(self.store, self.job, "unit", "collaboration")
        self.loop = AgentLoop(self.cp, self.job, lambda: None)
        self.state = self.loop.acquire("abc")

    async def test_real_concurrency_and_dependency_aware_reuse(self):
        policy = Policy()
        result = await self.loop.run(self.state, policy)
        self.assertEqual(set(result), {"a", "b", "c", "d"})
        self.assertEqual(policy.work.count("a"), 1)
        for k in "bcd":
            self.assertEqual(policy.work.count(k), 2)
        self.assertEqual(self.state["reused"], 1)
        self.assertEqual(self.state["stage"], "verified")
        self.assertTrue(policy.seen[1])
        with self.store.db() as db:
            self.assertEqual(db.execute("select count(result) from plan_nodes").fetchone()[0], 0)

    async def test_failure_blocks_children_but_finishes_sibling(self):
        class Bad(Policy):
            async def act(self, node, parents):
                result = await super().act(node, parents)
                if node.key == "a" and len(self.seen) == 1:
                    raise Revise("需要补列")
                return result

            async def review(self, *args):
                return True

        policy = Bad()
        await self.loop.run(self.state, policy)
        self.assertIn("需要补列", policy.seen[1][0])
        self.assertEqual(policy.work.count("c"), 1)

    async def test_block_cycles_before_any_call(self):
        for nodes in [
            [Node("one", "a", {}, ("absent",))],
            [Node("a", "a", {}, ("b",)), Node("b", "b", {}, ("a",))],
            [Node("a", "a", {}), Node("a", "b", {})],
            [Node("a", "a", {}, ("a", "a"))],
            [Node("bad-name", "a", {})],
            [],
        ]:
            with self.subTest(nodes=nodes), self.assertRaises(Revise):
                compile_graph(nodes, 12)

    async def test_round_limit_and_no_unverified_result(self):
        class Never(Policy):
            async def review(self, plan, results):
                return "true"

        with self.assertRaises(Clarify):
            await self.loop.run(self.state, Never())
        self.assertEqual(self.state["runs"], 3)
        self.assertNotEqual(self.state["stage"], "verified")

    async def test_repeated_rejected_plan_stops_early(self):
        class Repeating(Policy):
            async def plan(self, previous, feedback):
                return {"fixed": True}

        policy = Repeating()
        with self.assertRaisesRegex(Clarify, "两次计划"):
            await self.loop.run(self.state, policy)
        self.assertEqual(policy.reviews, 1)

    async def test_cancel_at_branch_discards_siblings_and_does_not_review(self):
        owner = self

        class Cancels(Policy):
            async def act(self, node, parents):
                owner.store.cancel(owner.job["id"], "owner")
                return {}

        policy = Cancels()
        with self.assertRaises(PlanStopped):
            await self.loop.run(self.state, policy)
        self.assertEqual(policy.reviews, 0)

    async def test_busy_and_corrupt_do_not_resume(self):
        self.loop.save(self.state, "execute", busy=True)
        self.store.recover()
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.get(self.job["id"], "owner")["state"], "interrupted")

    async def test_recover_respects_job_channel_and_digest(self):
        self.assertIsNone(Checkpoint(self.store, self.job, "unit", "collaboration").acquire({}))
        self.store.recover()
        job = self.store.claim()
        with self.assertRaises(ValueError):
            Checkpoint(self.store, job, "another", "collaboration").acquire({})
        fresh = AgentLoop(Checkpoint(self.store, job, "unit", "collaboration"), job, lambda: None)
        with self.assertRaises(Clarify):
            fresh.acquire("changed")
        with self.assertRaises(RuntimeError):
            self.cp.save(self.state)

    async def test_corrupt_snapshot_fails_closed(self):
        with self.store.db() as db:
            db.execute("update collaboration_runs set data=?", (json.dumps({"stage": "verified"}),))
        self.store.recover()
        self.assertIsNone(self.store.claim())


class BudgetTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_reservations_wait_for_actual_usage(self):
        state = {"attempts": 0, "spent": 0}
        meter = DecisionBudget(state, 3, 8500)
        reached = asyncio.Event()

        async def second():
            async with meter.reserve("coordinator", {}, [], SimpleNamespace(tokens=14)):
                reached.set()

        async with meter.reserve("coordinator", {}, [], SimpleNamespace(tokens=16)):
            waiting = asyncio.create_task(second())
            await asyncio.sleep(0)
            self.assertFalse(reached.is_set())
        await asyncio.wait_for(waiting, 2)
        self.assertEqual(state, {"attempts": 2, "spent": 30})
        self.assertEqual(meter.pending, 0)

    async def test_context_cap_and_missing_usage(self):
        state = {"attempts": 0, "spent": 0}
        meter = DecisionBudget(state, 1, 24000)
        span = SimpleNamespace(tokens=None)
        with self.assertRaises(Exhausted):
            async with meter.reserve("coordinator", {"doc": "密" * 10000}, [], span):
                self.fail()
        self.assertEqual(state["attempts"], 0)
        with self.assertRaises(TimeoutError):
            async with meter.reserve("coordinator", {}, [], span):
                raise TimeoutError
        self.assertGreater(state["spent"], 4000)
        with self.assertRaises(Exhausted):
            async with meter.reserve("coordinator", {}, [], span):
                self.fail()
