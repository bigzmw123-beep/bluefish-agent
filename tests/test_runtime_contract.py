"""Check shared execution policy, fail-closed recovery and scoped task references."""

import json
import tempfile
import unittest
from pathlib import Path

from bluefish_agent.agent_core.checkpoints import Checkpoint
from bluefish_agent.agent_core.jobs import TERMINAL, transition
from bluefish_agent.assistant import JobStore
from bluefish_agent.task_intake import candidates, resolve


class Contracts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = JobStore(Path(temp.name))

    def add(self, text, project="p", kind="task", files=()):
        job = self.store.create("owner", text, text, project_id=project, kind=kind)
        self.store.claim()
        self.store.finish(
            job["id"],
            "completed",
            "输出 JSON，不要发送我的摘要",
            artifacts=[{"name": n} for n in files],
        )
        return job["id"]

    def test_terminals_never_reenter(self):
        for state in TERMINAL:
            with self.assertRaises(ValueError):
                transition(state, "running")
        with self.assertRaises(ValueError):
            transition("running", "queued")
        self.assertEqual(transition("running", "queued", checkpoint=True), "queued")

    def test_stale_lease_cannot_publish(self):
        self.store.create("owner", "k", "x")
        job = self.store.claim()
        stale = Checkpoint(self.store, job, "qq", "repository")
        data = stale.acquire({"stage": "baseline"})
        self.assertEqual(self.store.recover(), 1)
        fresh = Checkpoint(self.store, self.store.claim(), "qq", "repository")
        self.assertEqual(fresh.acquire(None), data)
        with self.assertRaises(RuntimeError):
            stale.save(data)
        fresh.save(data)

    def test_checkpoint_corruption_never_requeues(self):
        self.store.create("owner", "k", "x")
        job = self.store.claim()
        Checkpoint(self.store, job, "qq", "repository").acquire({"stage": "test"})
        with self.store.db() as db:
            db.execute("update repository_runs set data='{}'")
        self.store.recover()
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.get(job["id"], "owner")["state"], "interrupted")

    def test_checkpoint_does_not_override_cancel(self):
        self.store.create("owner", "k", "x")
        job = self.store.claim()
        Checkpoint(self.store, job, "qq", "repository").acquire({"stage": "test"})
        self.store.cancel(job["id"], "owner")
        self.store.recover()
        self.assertIsNone(self.store.claim())

    async def test_text_only_reference_ignores_private_chat_and_summary(self):
        key = self.add("分析留存下滑")
        self.add("个人聊天", kind="chat")

        async def choose(messages):
            packet = json.loads(messages[-1]["content"])
            self.assertEqual([r["id"] for r in packet["候选"]], [key])
            self.assertNotIn("不要发送", str(packet))
            return json.dumps({"parent_id": key, "question": ""})

        self.assertEqual(
            (await resolve(self.store, "owner", "p", "留存分析再补充", choose))["parent_id"], key
        )

    async def test_recently_active_job_does_not_become_a_finished_parent(self):
        job = self.store.create("owner", "k", "写报告", project_id="p")

        async def choose(messages):
            return json.dumps({"parent_id": job["id"], "question": ""})

        result = await resolve(self.store, "owner", "p", "这份报告补上假设", choose)
        self.assertTrue(result["question"])
        self.assertFalse(result["parent_id"])

    async def test_explicit_id_does_not_cross_project(self):
        key = self.add("别的资料", "private")
        for text in ("续办 " + key + " 修改", "【工程历史 " + key + "】"):
            result = await resolve(self.store, "owner", "p", text, None)
            self.assertFalse(result["parent_id"])
            self.assertTrue(result["question"])

    def test_older_file_wins_against_recent_unrelated_tasks(self):
        key = self.add("最早记录", files=["shipping.py"])
        for n in range(11):
            self.add("日报" + str(n))
        rows = candidates(self.store, "owner", "p", query="给 shipping.py 加测试")
        self.assertEqual(len(rows), 8)
        self.assertIn(key, [r["id"] for r in rows])

    async def test_empty_project_deictic_reference_and_new_instruction(self):
        for text in ("把昨天讨论好的那版再发一次", "这周会上确认的那份呢", "重排原稿"):
            self.assertTrue((await resolve(self.store, "owner", "p", text, None))["question"])
        self.assertFalse(
            (await resolve(self.store, "owner", "p", "帮我整理一份预算模板", None))["question"]
        )

    async def test_vague_reference_needs_clarification(self):
        self.add("销售明细")
        self.add("采购明细")
        result = await resolve(self.store, "owner", "p", "继续那个", None)
        self.assertIn("采购明细", result["question"])
        self.assertFalse(result["parent_id"])
