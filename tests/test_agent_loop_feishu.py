"""Real inbox, coordinator, job store and file tools. No platform or model traffic."""

import hashlib
import json
import tempfile
import time
import unittest
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.business.feishu.message_classifier import MessageClassifier
from bluefish_agent.business.feishu.orchestration import FeishuSupervisor
from bluefish_agent.business.feishu.task_router import TaskRouter
from bluefish_agent.feishu_agent import FeishuAgent
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install
from bluefish_agent.teleagent_inbox import PersonalInbox


@unittest.skipUnless(find_spec("jsonschema"), "solver extra")
class InboxTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sent = []
        self.files = []
        self.decisions = []
        self.messages = 0
        self.peer = "ou_requester"
        self.account = "unit"
        self.sub = {"peer": self.peer, "chat": "oc_test", "since": 0}
        self.reader = SimpleNamespace(
            root=self.root,
            cli=SimpleNamespace(account=lambda: (self.account, "unit")),
            download=self.download,
        )
        self.sender = SimpleNamespace(send=self.send, send_file=self.send_file)
        self.inbox = PersonalInbox(self.reader, self.sender)
        self.store = JobStore(self.root / "jobs")
        work = self.root / "work"
        self.core = AssistantCore(self.store, Conversations(self.store, work))
        self.desktop = AsyncMock()
        self.core.register("dsh_desktop", self.desktop)
        self.addCleanup(self.desktop.run_job.assert_not_called)
        worker = install(self.core, work, {"api_key": "test-provider-key"}, "mock", "unit").solver
        worker.choose = self.choose
        self.agent = FeishuAgent(self.inbox, self.core)
        self.delegate = Mock(return_value={"action": "computer"})
        self.coordinator = FeishuSupervisor(
            self.inbox, SimpleNamespace(), self.delegate, self.agent.delegate_computer
        )
        self.agent.coordinator = self.coordinator
        self.inbox.coordinator = self.coordinator
        self.coordinator.execution_materials = SimpleNamespace(
            missing=lambda *a: False,
            prepare_initial=Mock(side_effect=AssertionError("duplicate attachment preview")),
        )
        self.router = TaskRouter(self.inbox, self.coordinator, self.core, MessageClassifier())

    def send(self, peer, text, key):
        self.sent.append((peer, text, key))
        return {"message_id": f"out{len(self.sent)}"}

    def send_file(self, peer, path, key, checksum):
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), checksum)
        self.files.append((peer, path.name, key, json.loads(path.read_text("utf-8"))))
        return {"message_id": f"file{len(self.files)}"}

    def download(self, chat, mid, kind, file_key):
        raw = "部门,退货金额\n技术,70\n研发,6\n".encode()
        path = self.root / "test.csv"
        path.write_bytes(raw)
        return {"path": path, "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}

    async def choose(self, packet, schemas):
        self.decisions.append(packet)
        if packet["mode"] == "auditor":
            return "assess_work", {"verdict": "pass", "reason": ""}
        if "用退货金额" not in packet["goal"]:
            return "plan_work", {
                "action": "clarify",
                "question": "哪一列是退款额？",
                "outputs": [],
                "metrics": [],
            }
        return "plan_work", {
            "action": "plan",
            "question": "",
            "outputs": ["summary.json"],
            "metrics": [
                {
                    "label": "退款额",
                    "bindings": [{"source": "s1", "column": "退货金额", "group_by": ""}],
                }
            ],
        }

    def route(self, text, *, kind="text", mid=""):
        self.messages += 1
        msg = {
            "message_id": mid or f"om_{self.messages}",
            "sender": {"id": self.peer},
            "create_time": time.time() + 1,
            "msg_type": kind,
            "content": text,
        }
        if self.router.capture(self.account, self.sub, [msg]):
            self.assertTrue(self.router.process_once())

    def current(self):
        record = self.coordinator.repository.get(self.account, self.task)
        return record["state"], json.loads(record["data"])

    async def create(self):
        self.route("/任务 【自主协作】汇总退款额，输出 summary.json")
        await self.agent.dispatch_once()
        with self.inbox.db() as db:
            self.task = db.execute("select task_id from tasks").fetchone()[0]
        self.route(json.dumps({"file_key": "file", "file_name": "test.csv"}), kind="file")
        self.assertTrue(self.coordinator.advance())
        self.assertEqual(self.current()[0], "delegated")
        await self.core.run_once()
        self.assertEqual(
            self.store.list()[0]["state"], "needs_clarification", self.store.list()[0]["error"]
        )
        self.tag = "[任务:" + self.task[:8] + "] "

    async def test_reply_and_file_follow_original_task(self):
        await self.create()
        await self.agent.deliver_once()
        await self.agent.deliver_once()
        self.assertEqual(self.current()[0], "needs_clarification")
        asks = [x for x in self.sent if x[2].startswith("clarify-")]
        self.assertEqual(len(asks), 1)
        self.assertIn(self.tag.strip(), asks[0][1])
        self.assertEqual(asks[0][0], self.peer)
        self.route(self.tag + "收到")
        self.assertEqual(self.current()[0], "needs_clarification")
        self.route(self.tag + "用退货金额这一列", mid="fix1")
        self.route(self.tag + "用退货金额这一列", mid="fix1")
        self.assertEqual(self.current()[0], "resuming")
        self.assertTrue(self.coordinator.advance())
        self.assertEqual(self.current()[0], "delegated")
        await self.core.run_once()
        job = self.store.list()[0]
        self.assertEqual(job["state"], "completed", job["error"])
        await self.agent.deliver_once()
        await self.agent.deliver_once()
        self.assertEqual(len(self.files), 1)
        self.assertEqual(self.files[0][0], self.peer)
        self.assertEqual(self.files[0][3]["metrics"][0]["overall"]["sum"], 76)
        self.assertEqual(self.current()[0], "completed")
        self.assertEqual(self.delegate.call_count, 1)
        self.assertEqual(len(self.store.list()), 2)
        self.coordinator.execution_materials.prepare_initial.assert_not_called()
        self.assertEqual(set(self.decisions[0]["inventory"]), {"s1"})
        self.assertNotIn("技术", str(self.decisions))

    async def test_lost_question_receipt_is_not_resent(self):
        await self.create()
        self.sender.send = Mock(side_effect=TimeoutError("unknown"))
        with self.assertRaises(TimeoutError):
            await self.agent.deliver_once()
        await self.agent.deliver_once()
        self.sender.send.assert_called_once()
        state, data = self.current()
        self.assertEqual(state, "needs_clarification")
        self.assertEqual(data["execution_question"]["notification"], "unknown")
        self.assertTrue(data["manual_review"])

    async def test_wrong_peer_or_chat_cannot_continue_a_wait(self):
        await self.create()
        await self.agent.deliver_once()
        selected = {"task_id": self.task, "relation": "requester"}
        for idx, (peer, chat) in enumerate([("other", "oc_test"), (self.peer, "other")]):
            self.router.commands.reply(
                self.account,
                selected,
                {"message_id": str(idx), "content": "用退货金额"},
                peer,
                chat,
            )
        self.assertEqual(self.current()[0], "needs_clarification")
        self.assertFalse(self.files)

    async def test_previously_cancelled_task_does_not_send_question(self):
        await self.create()
        self.router.commands.cancel(self.account, self.task)
        await self.agent.deliver_once()
        self.assertEqual(self.current()[0], "cancelled")
        self.assertFalse([s for s in self.sent if s[2].startswith("clarify-")])
