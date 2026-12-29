import asyncio
import tempfile
from pathlib import Path
import unittest
from collections import Counter
from bluefish_agent.assistant import JobStore
from bluefish_agent.agent_core.planning import PlanningRuntime
from bluefish_agent.supervisor.graph import validate, PlanStopped
from bluefish_agent.agent_core.model import InvalidDecision
from bluefish_agent.task_delivery import TaskDelivery


def node(key, *deps):
    return dict(id=key, role="research" if not deps else "execution", goal=key, deps=list(deps))


class PlanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = JobStore(Path(temp.name))
        self.store.create("owner", "key", "【并行规划】设计工具")
        self.job = self.store.claim()
        self.calls = Counter()
        self.nodes = [node("a"), node("b"), node("c", "a", "b")]
        self.runtime = PlanningRuntime(self.store, "test", self.model, timeout=4)

    async def model(self, prompt, packet, action, span):
        if action == "result":
            key = packet["node"]["id"]
            self.calls[key] += 1
            if key == "c":
                self.assertEqual(set(packet["previous"]), {"a", "b"})
            return dict(action=action, text="conclusion-" + key)
        self.calls[action] += 1
        if action == "plan":
            return dict(action=action, nodes=self.nodes)
        return dict(action=action, revise="", reason="")

    def test_bad_graphs_rejected(self):
        for nodes in (
            [node("a"), node("a")],
            [node("a", "b"), node("b", "a")],
            [node("a"), node("b", "c")],
            [node("a"), dict(node("b"), role="send")],
            [node(str(i)) for i in range(6)],
        ):
            with self.assertRaises(ValueError):
                validate(nodes)

    async def test_parallel_merge_and_checkpoint_reuse(self):
        barrier = asyncio.Barrier(2)

        async def model(prompt, packet, action, span):
            if action == "result" and not packet["previous"]:
                await barrier.wait()
            return await self.model(prompt, packet, action, span)

        self.runtime.generate = model
        result = await self.runtime.prepare(self.job)
        self.assertIn("conclusion-c", result)
        self.assertEqual(result, await self.runtime.prepare(self.job))
        self.assertEqual(sum(self.calls.values()), 5)

    async def test_review_invalidates_descendants_only_even_when_output_same(self):
        async def model(*args):
            value = await self.model(*args)
            if value["action"] == "review" and self.calls["review"] == 1:
                value.update(revise="a", reason="check boundary")
            return value

        self.runtime.generate = model
        self.assertIn("conclusion-c", await self.runtime.prepare(self.job))
        self.assertEqual(self.calls, Counter(plan=1, a=2, b=1, c=2, review=2))

    async def test_cancel_prevents_merge(self):
        async def model(*args):
            self.store.cancel(self.job["id"], "owner")
            return await self.model(*args)

        self.runtime.generate = model
        with self.assertRaises(PlanStopped):
            await self.runtime.prepare(self.job)
        self.assertEqual(self.calls, Counter(plan=1))

    async def test_retry_format_before_dispatch(self):
        async def model(*args):
            if args[2] == "review" and "format_hint" not in args[1]:
                raise InvalidDecision()
            return await self.model(*args)

        self.runtime.generate = model
        self.assertIn("conclusion-c", await self.runtime.prepare(self.job))

    async def test_cycle_never_runs_nodes(self):
        self.nodes = [node("a", "b"), node("b", "a")]
        self.assertEqual(await self.runtime.prepare(self.job), "")
        self.assertEqual(self.calls, Counter(plan=2))

    async def test_qq_prompt_carries_reviewed_advice(self):
        delivery = TaskDelivery(self.store, self.store.directory / "work")
        delivery.planning = self.runtime
        request = await delivery.request(self.job)
        self.assertIn("conclusion-c", request.prompt)

    async def test_simple_job_skips_model(self):
        self.assertFalse(await self.runtime.prepare(dict(self.job, task="帮我生成一个文件")))
        self.assertFalse(self.calls)

    async def test_timeout_discards_partial_work(self):
        async def hang(*args):
            await asyncio.Event().wait()

        self.runtime.generate = hang
        self.runtime.timeout = 0.05
        self.assertFalse(await self.runtime.prepare(self.job))
        with self.store.db() as db:
            self.assertEqual(db.execute("SELECT state FROM plan_nodes").fetchone()[0], "cancelled")
