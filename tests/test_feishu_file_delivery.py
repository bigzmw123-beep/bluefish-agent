from types import SimpleNamespace
from contextlib import contextmanager, closing
from pathlib import Path
import hashlib
import json
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from bluefish_agent.business.feishu.file_delivery import prepare_file_delivery
from bluefish_agent.business.feishu.coordinator import FeishuCoordinator
from bluefish_agent.feishu_reader import IdentityUnavailable, ReadError
from bluefish_agent.feishu_agent import FeishuAgent


class FileDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.tools = SimpleNamespace(
            owner_id=lambda: "ou_owner",
            resolve_person=Mock(return_value=("ou_person", "oc_person")),
        )
        self.data = {
            "requester": "ou_owner",
            "goal": "给林小舟发一个word文件，里面的内容就一句话，测试用",
            "checked": [],
        }

    def test_explicit_owner_recipient_is_separate_from_executor_goal(self):
        prepare_file_delivery(self.tools, self.data)
        self.assertEqual(self.data["file_recipient"]["peer"], "ou_person")
        self.assertNotIn("林小舟", self.data["execution_goal"])
        self.assertIn("测试用", self.data["execution_goal"])
        self.assertIn("不要调用飞书", self.data["execution_goal"])
        self.tools.resolve_person.assert_called_once_with("林小舟")
        self.data["goal"] = "不用发给同事了，只生成文件给我"
        with self.assertRaises(ReadError):
            prepare_file_delivery(self.tools, self.data)

    def test_other_requester_cannot_redirect_files(self):
        self.data["requester"] = "ou_other"
        with self.assertRaises(ReadError):
            prepare_file_delivery(self.tools, self.data)
        self.tools.resolve_person.assert_not_called()

    def test_private_source_material_is_not_implicitly_shared(self):
        self.data["checked"] = ["https://example.invalid/private"]
        with self.assertRaises(ReadError):
            prepare_file_delivery(self.tools, self.data)

    def test_ambiguous_person_does_not_create_delivery_target(self):
        self.tools.resolve_person.side_effect = ReadError("负责人不唯一")
        with self.assertRaises(ReadError):
            prepare_file_delivery(self.tools, self.data)
        self.assertNotIn("file_recipient", self.data)

    def test_ordinary_file_generation_keeps_original_recipient(self):
        self.data["goal"] = "给我发一个word文件，内容是测试用"
        prepare_file_delivery(self.tools, self.data)
        self.assertNotIn("file_recipient", self.data)


class IdentityRecoveryTests(unittest.TestCase):
    def test_identity_failure_before_claim_does_not_reopen_previous_task(self):
        coordinator = FeishuCoordinator.__new__(FeishuCoordinator)
        coordinator.current = ("account", "completed-task", {})
        coordinator.save = Mock()
        coordinator.inbox = SimpleNamespace(
            reader=SimpleNamespace(
                cli=SimpleNamespace(account=Mock(side_effect=IdentityUnavailable("暂未验证")))
            )
        )
        with self.assertRaises(IdentityUnavailable):
            coordinator.advance()
        self.assertIsNone(coordinator.current)
        coordinator.save.assert_not_called()

    def test_identity_failure_keeps_pending_action_resumable_without_notification(self):
        coordinator = FeishuCoordinator.__new__(FeishuCoordinator)
        data = {"pending": {"action": "computer"}}
        coordinator.current = ("account", "task", data)
        coordinator.save = Mock(return_value=True)
        coordinator.report_blocked = Mock()
        coordinator.block_current(IdentityUnavailable("暂未验证"))
        coordinator.save.assert_called_once_with("account", "task", "resuming", data)
        coordinator.report_blocked.assert_not_called()
        self.assertEqual(data["pending"]["action"], "computer")


class FileDeliveryPipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.workspaces = self.root / "workspaces"
        artifact = self.workspaces / "job" / "outputs/result.docx"
        artifact.parent.mkdir(parents=True)
        artifact.write_bytes(b"verified-artifact")
        self.final = {
            "id": "job",
            "state": "completed",
            "summary": "文件已生成并检查",
            "artifacts": [
                {
                    "relative_path": "outputs/result.docx",
                    "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest(),
                }
            ],
        }
        self.data = {
            "revision": 0,
            "claim": "token",
            "file_recipient": {"peer": "ou_colleague", "name": "同事"},
        }
        self.sender = SimpleNamespace(send_file=Mock(return_value={"message_id": "om_file"}))
        with self.db() as db:
            db.executescript(
                "CREATE TABLE tasks(account,task_id,peer,state,claim); CREATE TABLE agent_plans(account,task,state,data); CREATE TABLE executions(account,task,job,scope,claim);"
            )
            db.execute("INSERT INTO tasks VALUES('a','task','ou_owner','running','token')")
            db.execute(
                "INSERT INTO agent_plans VALUES('a','task','delegated',?)", (json.dumps(self.data),)
            )
            db.execute("INSERT INTO executions VALUES('a','task','job','scope','token')")
        self.result = None
        self.agent = FeishuAgent.__new__(FeishuAgent)
        self.agent.inbox = SimpleNamespace(
            db=self.db,
            reader=SimpleNamespace(cli=SimpleNamespace(account=lambda: ("a", "owner"))),
            sender=self.sender,
            complete=self.complete,
        )
        self.agent.core = SimpleNamespace(
            store=SimpleNamespace(get=lambda *args: self.final),
            conversations=SimpleNamespace(workspaces=self.workspaces),
        )
        self.agent.coordinator = SimpleNamespace(save=self.save)

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.root / "state.sqlite3")) as db:
            db.row_factory = sqlite3.Row
            with db:
                yield db

    def save(self, account, task, state, data):
        with self.db() as db:
            db.execute("UPDATE agent_plans SET state=?,data=?", (state, json.dumps(data)))
        return True

    def complete(self, task, claim, text, **kwargs):
        self.result = text
        with self.db() as db:
            db.execute("UPDATE tasks SET state='completed'")

    async def test_verified_file_goes_to_colleague_and_result_to_original_task(self):
        await self.agent.deliver_once()
        await self.agent.deliver_once()
        self.sender.send_file.assert_called_once()
        self.assertEqual(self.sender.send_file.call_args.args[0], "ou_colleague")
        self.assertEqual(self.result, "已将结果文件发给同事。")
        with self.db() as db:
            data = json.loads(db.execute("SELECT data FROM agent_plans").fetchone()[0])
        self.assertEqual(data["file_delivery_receipts"][0]["message_id"], "om_file")

    async def test_identity_loss_during_delivery_keeps_job_retryable(self):
        self.sender.send_file.side_effect = IdentityUnavailable("暂未验证")
        with self.assertRaises(IdentityUnavailable):
            await self.agent.deliver_once()
        with self.db() as db:
            self.assertEqual(db.execute("SELECT state FROM tasks").fetchone()[0], "running")
        self.assertIsNone(self.result)

    async def test_partial_executor_result_cannot_claim_successful_delivery(self):
        self.final["state"] = "partial"
        with self.assertRaises(ReadError):
            await self.agent.deliver_once()
        self.sender.send_file.assert_not_called()
        self.assertIsNone(self.result)
