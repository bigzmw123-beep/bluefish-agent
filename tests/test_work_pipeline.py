import datetime
import hashlib
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
import test_feishu_task_router as fixtures
from bluefish_agent.business.feishu.work_schedule import tick, schedule, reminders
from bluefish_agent.business.feishu.quality import check_delivery
from bluefish_agent.agent_core.artifact_checks import inspect_outputs
from bluefish_agent.assistant import JobStore
from bluefish_agent.task_context import save_input


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = JobStore(self.root)
        c = self.case = fixtures.RouterTests()
        c.setUp()
        self.addCleanup(c.doCleanups)
        c.router.work_only = True

    def test_input_idempotency_and_boundaries(self):
        def save(account="a", task="task", body=b"one"):
            return save_input(self.store, account, "fixture.csv", body, task_id=task)["id"]

        first = save()
        self.assertEqual(first, save())
        self.assertNotIn(first, [save("b"), save(task="other"), save(body=b"new")])
        (self.root / "inputs" / first / "fixture.csv").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            save()

    def test_work_queue_order_without_preemption(self):
        store = self.store
        original = store.create("a", "1", "running")
        store.claim()
        store.create("a", "2", "normal")
        due = store.create("a", "3", "due", schedule={"due": 99})
        urgent = store.create("a", "4", "urgent", schedule={"priority": 1})
        self.assertIsNone(store.claim())
        store.finish(original["id"], "completed")
        self.assertEqual(store.claim()["id"], urgent["id"])
        store.finish(urgent["id"], "completed")
        self.assertEqual(store.claim()["id"], due["id"])

    def test_schedule_parsing(self):
        now = datetime.datetime(2026, 12, 31, 11).timestamp()
        value = schedule("【加急】明天下午3点前给我", now)
        self.assertEqual(
            value, {"priority": 1, "due": datetime.datetime(2027, 1, 1, 15).timestamp()}
        )
        self.assertEqual(schedule("明天15:00开会", now), {})
        self.assertEqual(schedule("截止今天25:60", now), {})

    def test_reminder_once_and_stop_on_cancel(self):
        c = self.case
        task, _ = c.task("【加急】今天15:00前发我")
        data = c.plan(task)[1]
        due = data["due"]
        tick(c.inbox, due - 1801)
        self.assertFalse(c.sent)
        tick(c.inbox, due - 1200)
        tick(c.inbox, due + 20)
        self.assertEqual(len(c.sent), 1)
        c.router.cancel("a", task)
        tick(c.inbox, due + 50)
        self.assertEqual(len(c.sent), 1)

    def test_follow_uses_only_previous_contact_with_opt_in(self):
        data = {"wait": {"since": 1, "message_id": "m", "peer": "other"}, "requester": "owner"}
        self.assertEqual([r[1] for r in reminders("waiting", data, 90000)], ["owner"])
        data["original_goal"] = "【自动催办】帮我找资料"
        self.assertEqual([r[1] for r in reminders("waiting", data, 90000)], ["owner", "other"])
        self.assertEqual(list(reminders("resuming", data, 90000)), [])

    def test_feedback_is_scoped_and_does_not_launch(self):
        c = self.case
        c.route("你好")
        c.route("/纠正 工作问答")
        with c.inbox.db() as db:
            self.assertEqual(
                tuple(db.execute("SELECT predicted,corrected FROM intent_feedback").fetchone()),
                ("chat", "work_question"),
            )
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)
        from bluefish_agent.business.feishu.feedback import examples

        self.assertEqual(
            examples(c.inbox, "a", "oc_peer", "ou_peer"),
            [{"message": "你好", "label": "work_question"}],
        )
        self.assertFalse(examples(c.inbox, "a", "oc_peer", "other"))
        c.sub = {"peer": "other", "chat": "other", "since": 0}
        c.route("/纠正 新任务")
        self.assertIn("没有找到", c.sent[-1][1])

    def test_validation_rejects_corruption_and_bad_formats(self):
        for name, raw in [("bad.py", b"x="), ("bad.csv", b"x,y\n1"), ("bad.json", b"{")]:
            path = self.root / name
            path.write_bytes(raw)
            entry = {"relative_path": name, "sha256": hashlib.sha256(raw).hexdigest()}
            errors, repairable = inspect_outputs(self.root, [entry], "")
            self.assertTrue(errors and repairable)
            path.write_bytes(b"tampered")
            self.assertEqual(inspect_outputs(self.root, [entry], "")[1], False)

    def test_bad_artifact_revises_once_then_holds(self):
        c = self.case
        task, _ = c.task("生成 a.json", "delegated")
        c.core.conversations = SimpleNamespace(workspaces=self.root)
        agent = SimpleNamespace(
            core=c.core, inbox=c.inbox, task_repository=c.coordinator.repository
        )
        with c.inbox.db() as db:
            db.execute(
                "INSERT INTO executions VALUES(?,?,?,?,?)", ("a", task, "job", "scope", "claim")
            )
        job = {"id": "job", "artifacts": []}
        self.assertFalse(check_delivery(agent, "a", task, c.plan(task)[1], job))
        state, data = c.plan(task)
        self.assertEqual((state, data["revision"]), ("resuming", 1))
        c.coordinator.save("a", task, "delegated", data)
        self.assertFalse(check_delivery(agent, "a", task, data, job))
        self.assertEqual(c.plan(task)[0], "needs_attention")
        self.assertEqual(len(c.sent), 1)
