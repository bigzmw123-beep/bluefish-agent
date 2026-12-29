import unittest
from unittest.mock import Mock
import test_feishu_task_router as fixtures
from bluefish_agent.business.feishu.message_classifier import MessageClassifier


class WorkTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.RouterTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.router.work_only = True
        self.case.router.chat_response = Mock(return_value="工作知识回答")

    def test_silent_notifications_leave_active_task_untouched(self):
        c = self.case
        task, _ = c.task()
        c.model = Mock(side_effect=AssertionError("unexpected model"))
        for text in ["会议取消了", "不用回复", "你好", "谢谢", "不要取消", "不需要处理"]:
            c.route(text)
        self.assertFalse(c.sent)
        self.assertEqual(c.plan(task)[0], "searching")
        c.router.chat_response.assert_not_called()

    def test_work_question_no_task_or_history(self):
        c = self.case
        c.model = lambda packet: {"action": "work_question"}
        c.route("缓存穿透是什么意思")
        c.router.chat_response.assert_called_once_with("缓存穿透是什么意思", {})
        self.assertEqual(c.sent[0][1], "工作知识回答")
        with c.inbox.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 0)

    def test_notification_model_does_not_reply(self):
        c = self.case
        c.model = lambda packet: {"action": "chat"}
        c.route("周会挪到四点")
        self.assertFalse(c.sent)

    def test_new_request_not_status_or_followup(self):
        c = self.case
        task, _ = c.task()
        c.model = Mock(side_effect=AssertionError("unexpected model"))
        c.route("帮我整理项目进度报告")
        self.assertEqual(c.plan(task)[0], "searching")
        with c.inbox.db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM tasks").fetchone()[0], 2)

    def test_model_cannot_cancel_by_keyword(self):
        c = self.case
        task, _ = c.task()
        c.model = lambda packet: {"action": "cancel", "task_id": task}
        c.route("取消按钮应该放在哪里")
        self.assertEqual(c.plan(task)[0], "searching")

    def test_cancel_ambiguous_never_guesses(self):
        c = self.case
        a, _ = c.task()
        b, _ = c.task("生成报告")
        c.model = Mock(side_effect=AssertionError("unexpected model"))
        c.route("取消这个任务")
        self.assertEqual([c.plan(i)[0] for i in (a, b)], ["searching", "searching"])
        self.assertIn("哪项任务", c.sent[-1][1])

    def test_revision_request_is_not_archived_as_an_ordinary_reply(self):
        c = self.case
        task, _ = c.task("季度回归报告")
        other, _ = c.task("查接口说明")
        c.model = lambda packet: {"action": "reply", "task_id": task}
        c.route("季度回归那个再补一列复现概率")
        self.assertEqual(c.plan(task)[0], "resuming")
        self.assertEqual(c.plan(other)[0], "searching")

    def test_limit_context(self):
        model = Mock(return_value={"action": "chat"})
        MessageClassifier(model).classify(
            "例会调整", [], {"recent": [{"role": "user", "text": "x" * 800}] * 10}
        )
        recent = model.call_args.args[0]["conversation"]["recent"]
        self.assertEqual(len(recent), 4)
        self.assertEqual(len(recent[0]["text"]), 220)
