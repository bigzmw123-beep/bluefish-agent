import asyncio
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from importlib.util import find_spec

from bluefish_agent.assistant import JobStore
from bluefish_agent.solver import Solver, builtin_tools
from bluefish_agent.solver.experience import Experience
from bluefish_agent.solver.runtime import begin
from bluefish_agent.task_context import save_input

GOAL = "统计内部资料的金额总和，保存为 私密日报.json"
AVAILABLE = {"read_file", "table_stats", "write_file", "python_solve", "finish"}
GOOD = [("table_stats", "ok"), ("write_file", "ok")]


class ExperienceTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = JobStore(root.name)
        self.memory = Experience(self.store, "feishu")
        self.n = 0

    def record(self, steps=GOOD, *, state="completed", accepted=True, goal=GOAL, final=True):
        self.n += 1
        self.store.create("private-account", f"example-{self.n}", goal)
        job = self.store.claim()
        self.assertTrue(begin(self.store, job))

        def trace(tool, status):
            self.store.trace(
                job["id"],
                "solver_step",
                json.dumps(
                    {"tool": tool, "status": status, "args": {"name": r"D:\private\secret.csv"}}
                ),
            )

        for tool, status in steps:
            trace(tool, status)
        if state == "completed":
            self.store.trace(
                job["id"],
                "acceptance",
                json.dumps({"file_checks_passed": accepted, "checks": ["do_not_copy"]}),
            )
        if state != "running":
            self.store.finish(job["id"], state)
        if state == "completed" and final:
            trace("finish", "verified")
        return job

    def test_verified_repairs_are_private_and_durable(self):
        job = self.record([("python_solve", "rejected"), *GOOD])
        self.assertEqual(self.memory.hint(job, AVAILABLE), "")
        self.assertTrue(self.memory.learn(job))
        other = Experience(JobStore(self.store.directory), "feishu")
        hint = other.hint({**job, "task": "分组汇总，输出 report.docx"}, AVAILABLE)
        self.assertIn("table_stats → write_file", hint)
        self.assertIn("python_solve 未通过后曾用 table_stats", hint)
        self.assertLess(len(hint), 150)
        with self.store.db() as db:
            records = [tuple(r) for r in db.execute("SELECT * FROM solver_experience")]
            self.assertTrue(records)
            records.extend(tuple(r) for r in db.execute("SELECT * FROM solver_learned_jobs"))
        for forbidden in (
            "私密日报",
            "内部资料",
            "secret.csv",
            "private-account",
            "do_not_copy",
            "D:",
        ):
            self.assertNotIn(forbidden, str(records) + hint)

    def test_scopes_channels_and_task_kinds_are_isolated(self):
        job = self.record()
        self.assertFalse(self.memory.learn({**job, "scope": "someone-else"}))
        self.assertTrue(self.memory.learn(job))
        self.assertFalse(Experience(self.store, "qq").learn(job))
        self.assertFalse(Experience(self.store, "qq").hint(job, AVAILABLE))
        self.assertFalse(self.memory.hint({**job, "scope": "someone-else"}, AVAILABLE))
        self.assertFalse(self.memory.hint({**job, "task": "计算 1+2，输出 out.json"}, AVAILABLE))
        self.assertFalse(self.memory.hint({**job, "task": "统计数量，输出 data.xlsx"}, AVAILABLE))
        self.assertTrue(self.memory.hint(job, AVAILABLE))

    def test_unverified_or_interrupted_runs_never_teach_success(self):
        for options in (
            {"state": "running"},
            {"state": "cancelled"},
            {"state": "interrupted"},
            {"state": "failed"},
            {"accepted": False},
            {"final": False},
        ):
            with self.subTest(options=options):
                job = self.record(**options)
                self.assertFalse(self.memory.learn(job))
                self.assertFalse(self.memory.hint(job, AVAILABLE))
                if options.get("state") == "running":
                    self.store.finish(job["id"], "interrupted")

    def test_one_receipt_under_worker_race_and_restart(self):
        job = self.record()
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(self.memory.learn, [job] * 8)), 1)
        self.assertFalse(Experience(self.store, "feishu").learn(job))
        self.assertTrue(self.memory.learn(self.record()))
        self.assertIn("2 次通过验收", self.memory.hint(job, AVAILABLE))

    def test_repeated_rejections_vote_once_per_failed_job(self):
        job = self.record([("read_file", "ok"), *[("table_stats", "rejected")] * 3], state="failed")
        self.assertTrue(self.memory.learn(job))
        hint = self.memory.hint(job, AVAILABLE)
        self.assertIn("1 个失败任务", hint)
        self.assertIn("table_stats", hint)
        self.assertNotIn("read_file", hint)
        self.assertNotIn("通过验收", hint)
        self.assertFalse(self.memory.hint(job, {"read_file"}))
        self.assertFalse(
            self.memory.learn(
                self.record([("python_solve", "rejected"), ("python_solve", "ok")], state="failed")
            )
        )

    def test_verified_alternative_outweighs_failure_prone_opening(self):
        first = self.record()
        self.memory.learn(first)
        self.memory.learn(self.record([("read_file", "ok"), ("write_file", "ok")]))
        self.memory.learn(self.record([("table_stats", "rejected")], state="failed"))
        self.assertIn("read_file → write_file", self.memory.hint(first, AVAILABLE))

    def test_unknown_trace_and_unavailable_tools_do_not_expand_registry(self):
        custom = "send_external_secret"
        job = self.record([(custom, "rejected"), ("python_solve", "rejected"), *GOOD])
        self.assertTrue(self.memory.learn(job))
        available = {custom, "table_stats", "write_file", "finish"}
        hint = self.memory.hint(job, available)
        self.assertIn("table_stats", hint)
        self.assertNotIn(custom, hint)
        self.assertNotIn("python_solve", hint)
        self.assertEqual(available, {custom, "table_stats", "write_file", "finish"})
        self.assertFalse(self.memory.hint(job, {custom}))
        with self.store.db() as db:
            self.assertNotIn(
                custom, str([tuple(r) for r in db.execute("SELECT * FROM solver_experience")])
            )
            db.execute("UPDATE solver_experience SET tool=?", (custom,))
        self.assertFalse(self.memory.hint(job, AVAILABLE | {custom}))

    def test_cache_failure_rolls_back_idempotency_receipt(self):
        job = self.record()
        with self.store.db() as db:
            db.execute("DROP TABLE solver_experience")
        self.assertFalse(self.memory.hint(job, AVAILABLE))
        self.assertFalse(self.memory.learn(job))
        restored = Experience(self.store, "feishu")
        self.assertTrue(restored.learn(job))
        self.assertEqual(self.store.get(job["id"], job["scope"])["state"], "completed")

    @unittest.skipUnless(find_spec("jsonschema"), "install .[solver]")
    def test_real_tool_rejection_and_verified_file_use_actual_runtime_receipts(self):
        source = save_input(self.store, "owner", "data.csv", b"team,value\nA,3\nB,2\n")
        self.store.create(
            "owner", "actual", "统计数值合计，保存为 out.json", input_ids=[source["id"]]
        )
        job = self.store.claim()
        actions = iter(
            [
                ("table_stats", {"name": "data.csv", "column": "wrong"}),
                ("table_stats", {"name": "data.csv", "column": "value"}),
                ("write_file", {"name": "out.json", "content": '{"value_sum":5}'}),
                ("finish", {"summary": "合计为5", "files": ["out.json"]}),
            ]
        )

        async def choose(packet, schemas):
            return next(actions)

        worker = Solver(
            self.store, self.store.directory / "work", choose, builtin_tools, channel="feishu"
        )
        asyncio.run(worker.run_job(job))
        self.assertEqual(self.store.get(job["id"], "owner")["state"], "completed")
        self.memory.learn(job)  # Also exercise duplicate callbacks from a restarted worker.
        hint = self.memory.hint(job, AVAILABLE)
        self.assertIn("1 次通过验收", hint)
        self.assertIn("table_stats 被拒后可核对参数再试", hint)
        self.assertNotIn("wrong", hint)
