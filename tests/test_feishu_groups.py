import json, time, tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
import hashlib
from bluefish_agent.assistant import JobStore
from bluefish_agent.feishu_reader import FeishuReader, ReadError
from bluefish_agent.feishu_sender import FeishuSender
from bluefish_agent.teleagent_inbox import PersonalInbox
from bluefish_agent.business.feishu.group_bridge import GroupBridge
from bluefish_agent.business.feishu.coordinator import FeishuCoordinator
from bluefish_agent.business.feishu.task_router import TaskRouter
from bluefish_agent.business.feishu.message_classifier import MessageClassifier


class GroupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.calls = []

        def call(*args):
            self.calls.append(args)
            if args[0] == "auth":
                return {"identities": {"user": {"openId": "ou_self"}}}
            if args[0] == "contact":
                return {
                    "data": {
                        "users": [
                            {"open_id": args[args.index("--user-ids") + 1], "is_cross_tenant": True}
                        ]
                    }
                }
            return {"data": {"message_id": "om_out_" + str(len(self.calls)), "chat_id": "oc_group"}}

        cli = SimpleNamespace(
            root=self.root,
            account=lambda: ("a", "本人"),
            call=call,
            _execute=lambda args: {"data": {"content": "群公告验收内容"}},
        )
        self.reader = FeishuReader(cli, self.root)
        self.reader.sync = lambda chat: None
        self.sender = FeishuSender(cli)
        self.inbox = PersonalInbox(self.reader, self.sender)
        self.core = SimpleNamespace(store=SimpleNamespace(cancel=lambda *a: None))
        self.coordinator = FeishuCoordinator(
            self.inbox,
            SimpleNamespace(),
            lambda d: None,
            lambda *a: self.fail("no private executor"),
        )
        self.inbox.message_router = TaskRouter(
            self.inbox, self.coordinator, self.core, MessageClassifier()
        )
        self.bridge = GroupBridge(self.inbox)
        self.policy = [
            {"chat_id": "oc_group", "enabled": True, "since": 0, "test_bot_ids": ["cli_actor"]}
        ]
        self.save_policy()

    def save_policy(self):
        self.bridge.path.write_text(
            json.dumps({"account": "a", "groups": self.policy}), encoding="utf-8"
        )

    def message(
        self, actor="cli_actor", chat="oc_group", text="/任务 生成Markdown报告", kind="text"
    ):
        mid = "om_" + str(time.time_ns())
        m = {
            "message_id": mid,
            "create_time": time.time() + 1,
            "sender": {"id": actor},
            "msg_type": kind,
            "content": json.dumps({"text": text}),
        }
        with self.reader.db() as db:
            db.execute("INSERT INTO messages VALUES(?,?,?,?)", ("a", chat, mid, json.dumps(m)))
        return m

    def test_group_command_ack_uses_chat_id_and_is_deduplicated(self):
        self.message()
        self.assertEqual(self.bridge.poll(), 1)
        self.inbox.message_router.process_once()
        self.assertEqual(self.bridge.poll(), 0)
        sent = [c for c in self.calls if c[:2] == ("im", "+messages-send")]
        self.assertEqual(len(sent), 1)
        self.assertIn("--chat-id", sent[0])
        self.assertNotIn("--user-id", sent[0])

    def test_actor_and_group_context_are_separate(self):
        a = self.sender.group_destination("oc_group", "cli_actor")
        b = self.sender.group_destination("oc_group", "ou_other")
        c = self.sender.group_destination("oc_other", "cli_actor")
        self.assertEqual(len({a, b, c}), 3)

    def test_unapproved_group_and_external_actor_are_not_processed(self):
        self.message(chat="oc_other")
        self.message(actor="ou_external")
        self.assertEqual(self.bridge.poll(), 0)

    def test_disabled_group_prevents_late_outbound(self):
        target = self.sender.group_destination("oc_group", "cli_actor")
        self.policy[0]["enabled"] = False
        self.save_policy()
        with self.assertRaises(ReadError):
            self.sender.send(target, "结果", "group-disabled-test")

    def test_group_announcement_and_file_listing_are_scoped(self):
        target = self.sender.group_destination("oc_group", "cli_actor")
        self.assertEqual(self.bridge.announcement(target)["content"], "群公告验收内容")
        self.assertEqual(self.bridge.files(target)["files"], [])
        other = self.sender.group_destination("oc_other", "cli_actor")
        with self.assertRaises(ReadError):
            self.bridge.announcement(other)

    def test_normal_group_chat_does_not_trigger_agent(self):
        self.message(text="大家早上好")
        self.assertEqual(self.bridge.poll(), 0)

    def test_group_attachment_reuse_requires_same_group_provenance(self):
        from bluefish_agent.business.feishu.permission_workflow import PermissionWorkflow

        target = self.sender.group_destination("oc_group", "cli_actor")
        tools = SimpleNamespace(share_allowed=lambda *a: False)
        workflow = PermissionWorkflow(self.inbox, tools, lambda *a: True)
        data = {
            "requester": target,
            "steps": [
                {
                    "tool": "group_file_input",
                    "result": {"source_chat": "oc_group", "message_id": "om_file"},
                }
            ],
        }
        self.assertTrue(
            workflow.delivery_permissions("a", "task", data, ["attachment:om_file"], {})
        )
        data["steps"][0]["result"]["source_chat"] = "oc_other"
        self.assertFalse(
            workflow.delivery_permissions("a", "task", data, ["attachment:om_file"], {})
        )
        self.assertIn("pending_share", data)
        data["steps"].append(
            {"tool": "read_doc", "argument": "attachment:own", "result": {"provider": target}}
        )
        self.assertTrue(workflow.delivery_permissions("a", "task", data, ["attachment:own"], {}))
        data["steps"][-1]["result"]["provider"] = self.sender.group_destination(
            "oc_other", "cli_actor"
        )
        self.assertFalse(workflow.delivery_permissions("a", "task", data, ["attachment:own"], {}))

    def test_group_decision_does_not_include_private_responsibility_facts(self):
        from unittest.mock import patch
        from bluefish_agent.business.feishu.tools import make_decider

        tools = SimpleNamespace(policy=lambda: {"responsibilities": {"private": "secret"}})
        with patch(
            "bluefish_agent.business.feishu.tools.json_decision",
            return_value={"action": "group_files"},
        ) as decide:
            make_decider({}, "test-model", tools)(
                {"requester": "group:actor", "goal": "读取群文件", "steps": [], "checked": []}
            )
        packet = decide.call_args.args[3]
        self.assertEqual(packet["conversation_type"], "group")
        self.assertEqual(packet["responsibility_facts"], {})

    def test_group_file_becomes_scoped_immutable_input_once(self):
        message = self.message(kind="file")
        message["content"] = json.dumps({"file_key": "file_actual", "file_name": "group.csv"})
        with self.reader.db() as db:
            db.execute(
                "UPDATE messages SET payload=? WHERE message_id=?",
                (json.dumps(message), message["message_id"]),
            )
        path = self.root / "source.csv"
        path.write_bytes(b"a,b\n1,2\n")
        calls = []

        def download(*args):
            calls.append(args)
            return {
                "path": str(path),
                "size": path.stat().st_size,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }

        self.reader.download = download
        target = self.sender.group_destination("oc_group", "cli_actor")
        data = {
            "requester": target,
            "steps": [{"tool": "group_files", "result": self.bridge.files(target)}],
        }
        core = SimpleNamespace(store=JobStore(self.root / "jobs"))
        first = self.bridge.prepare_file(message["message_id"], data, core)
        second = self.bridge.prepare_file(message["message_id"], data, core)
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(data["prepared_input_ids"]), 1)

    def test_group_file_send_uses_group_destination(self):
        path = self.root / "result.txt"
        path.write_bytes(b"result")
        target = self.sender.group_destination("oc_group", "cli_actor")
        self.sender.send_file(
            target, path, "group-file-test", hashlib.sha256(path.read_bytes()).hexdigest()
        )
        self.assertIn("--chat-id", self.calls[-1])
        self.assertIn("--file", self.calls[-1])

    def test_group_task_cannot_call_private_search(self):
        self.message()
        self.bridge.poll()
        self.inbox.message_router.process_once()
        with self.inbox.db() as db:
            task = dict(db.execute("SELECT * FROM tasks").fetchone())
        self.coordinator.accept("a", task)
        self.coordinator.decide = lambda data: {"action": "search_local", "query": "私人日记"}
        self.coordinator.advance()
        with self.inbox.db() as db:
            state = db.execute("SELECT state FROM agent_plans").fetchone()[0]
        self.assertEqual(state, "needs_clarification")

    def test_mention_can_trigger_group_request(self):
        message = self.message(text="@_user_1 /任务 生成报告")
        message["mentions"] = [{"key": "@_user_1", "id": {"open_id": "ou_self"}}]
        with self.reader.db() as db:
            db.execute(
                "UPDATE messages SET payload=? WHERE message_id=?",
                (json.dumps(message), message["message_id"]),
            )
        self.assertEqual(self.bridge.poll(), 1)
        self.inbox.message_router.process_once()
        with self.inbox.db() as db:
            goal = db.execute("SELECT content FROM tasks").fetchone()[0]
        self.assertEqual(goal, "生成报告")
