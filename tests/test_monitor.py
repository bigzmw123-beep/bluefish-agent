import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bluefish_agent.assistant import JobStore
from bluefish_agent.agent_core.model_telemetry import ModelTelemetry
from bluefish_agent.monitor.desktop import Panel, page
from bluefish_agent.monitor.reader import connect, safe
from bluefish_agent.solver.project.checkpoint import Journal
from bluefish_agent.solver.project.testing import fingerprint
from bluefish_agent.solver.project.delivery import bundle
from bluefish_agent.supervisor.graph import Journal as Graph


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "任务"
        self.store = JobStore(self.home)
        self.api = Panel(
            (
                self.home,
                {
                    "qq": (self.store.path, "qq", False),
                    "missing": (self.home / "absent", "qq", False),
                },
            )
        )

    def job(self):
        self.store.create("owner", "event", "我的任务", "内部标题")
        return self.store.claim()

    def test_readonly_missing_source(self):
        self.assertIn("error", self.api.read("missing"))
        self.assertFalse((self.home / "absent").exists())
        self.assertIn("error", self.api.read("../"))
        with connect(self.store.path) as db, self.assertRaises(sqlite3.OperationalError):
            db.execute("DELETE FROM jobs")

    def test_mask_and_hide_chat(self):
        self.job()
        self.store.create("owner", "next", "聊天内容", kind="chat")
        raw = self.api.read("qq")
        self.assertEqual(len(raw["items"]), 1)
        self.assertNotIn("内部标题", str(raw))
        self.assertNotIn("聊天内容", str(raw))
        self.assertEqual(self.api.read("qq", "", True)["items"][0]["name"], "内部标题")
        self.assertNotIn("abcdef", safe("任务 密码 abcdef"))

    def test_usage_unknown_and_isolation(self):
        job = self.job()
        for account, channel, total in [
            ("owner", "qq", 45),
            ("owner", "qq", None),
            ("other", "qq", 99),
            ("owner", "feishu", 55),
        ]:
            metrics = ModelTelemetry(self.store.db, channel, account)
            with metrics.bind(principal="owner", parent=job["id"], agent="solver") as span:
                span.start("m", "test", 128)
                span.finish("completed", {"total_tokens": total})
        data = self.api.read("qq")
        self.assertEqual(data["items"][0]["usage"]["tokens"], 45)
        self.assertEqual(data["items"][0]["usage"]["unknown"], 1)
        self.assertEqual(len(data["detail"]["calls"]), 2)

    def test_graph_does_not_copy_private_results(self):
        graph = Graph(self.store, "qq", self.job())
        with self.store.db() as db:
            for key, deps in [("a", []), ("b", ["a"])]:
                db.execute(
                    "INSERT INTO plan_nodes VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        *graph.scope,
                        key,
                        "sig",
                        "research",
                        json.dumps(deps),
                        "done",
                        1,
                        2,
                        "private-result",
                        "",
                    ),
                )
        r = self.api.read("qq")
        self.assertEqual(r["detail"]["nodes"][1]["deps"], [0])
        self.assertNotIn("private-result", str(r))

    def test_scope_checked_before_export(self):
        job = self.job()
        state = dict(
            files={"main.py": "pass", "extra.py": "pass"},
            cases=[{"input": 1, "expected": 1}],
            image="image",
            description="工具",
            runs=1,
            stage="verified",
            passed=1,
            case_source="测试",
            modules={"main.py": "入口", "extra.py": "工具"},
            version=dict(number=1),
        )
        state["verified"] = fingerprint(state)
        journal = Journal(self.store, job, "qq")
        journal.acquire(state)
        self.store.finish(job["id"], "completed", "完成")
        self.assertEqual(
            bundle(state, ()), bundle(json.loads(json.dumps(state, sort_keys=True)), ())
        )
        with patch("bluefish_agent.monitor.desktop.restore", return_value="export.zip") as fn:
            self.assertIn("error", self.api.export_version("qq", job["id"], "e" * 16))
            fn.assert_not_called()
            self.assertEqual(
                self.api.export_version("qq", job["id"], job["id"]), {"saved": "export.zip"}
            )

    def test_markup_has_no_remote_assets(self):
        html = page("qq")
        self.assertNotIn("__CHANNEL__", html)
        self.assertNotIn("https://", html)
        self.assertIn("版本与差异", html)

    def test_no_evaluation_writes_to_live_queue(self):
        report = self.api.evaluate(True)
        self.assertEqual(sum(row["passed"] for row in report["groups"]), 120)
        self.assertEqual(self.store.list(), [])
        self.assertEqual(report, self.api.evaluate())
