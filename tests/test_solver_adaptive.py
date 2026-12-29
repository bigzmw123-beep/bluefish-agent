"""Adaptive project execution with scripted decisions and no external I/O."""

import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from test_solver_project import BAD, CASES, CONFIG, ENTRY, GOAL, GOOD, PLAN, StopProcess, write

from bluefish_agent.agent_core.model import DecisionError
from bluefish_agent.assistant import JobStore
from bluefish_agent.solver import Solver, builtin_tools
from bluefish_agent.solver.project import replanning
from bluefish_agent.solver.project.checkpoint import Journal
from bluefish_agent.solver.transport import TransientDecision, request_tool
from bluefish_agent.task_context import save_input

FIX = (
    "plan_fix",
    {
        "strategy": "algorithm",
        "targets": ["sums.py"],
        "reason": "private_reason",
        "check": "verify",
    },
)
HIDDEN = [{"input": [x], "expected": x} for x in (99101, 99102, 99103)]


@unittest.skipUnless(find_spec("jsonschema"), "solver extra")
class Adaptive(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.store = JobStore(root / "db")
        self.commands = []
        self.sent = []

        async def choose(packet, schemas):
            self.sent.append(json.loads(json.dumps(packet)))
            result = self.commands.pop(0)
            if isinstance(result, Exception):
                raise result
            return result

        self.worker = Solver(
            self.store,
            root / "work",
            choose,
            builtin_tools,
            docker=CONFIG,
            adaptive=True,
            channel="local",
        )

    def job(self, project="first", hidden=False):
        data = {"cases.json": json.dumps(CASES), "main.py": ENTRY, "sums.py": BAD}
        if hidden:
            data["holdout.json"] = json.dumps(HIDDEN)
        ids = [save_input(self.store, "owner", k, v.encode())["id"] for k, v in data.items()]
        self.store.create("owner", project, GOAL, input_ids=ids, project_id=project)
        return self.store.claim()

    def run_guest(self, ctx, *, state, config):
        valid = state["files"].get("sums.py") == GOOD
        if valid:
            return {"passed": len(state["cases"]), "failures": []}
        return {"passed": 1, "failures": [{"case": 2, "observed": 0}]}

    async def run_job(self, job):
        with patch("bluefish_agent.solver.project.testing.run", side_effect=self.run_guest):
            await self.worker.run_job(job, engineering=True)
        return self.store.get(job["id"], "owner")["state"]

    def events(self, kind):
        with self.store.db() as db:
            return [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT text FROM task_timeline WHERE kind=? ORDER BY id", (kind,)
                )
            ]

    async def test_scoped_cross_project_vocabulary(self):
        for name in ("one", "two"):
            self.commands = [PLAN, FIX, write(sums=GOOD)]
            self.assertEqual(await self.run_job(self.job(name)), "completed")
        packets = [p for p in self.sent if p["mode"] == "replan"]
        self.assertFalse(packets[0]["experience"])
        learned = packets[1]["experience"]
        self.assertEqual(learned[0]["strategy"], "algorithm")
        self.assertNotIn("private_reason", str(learned))
        self.assertFalse(
            replanning.experience(self.worker, {"scope": "other", "id": "x"}, "output")
        )
        self.worker.metrics.channel = "feishu"
        self.assertFalse(
            replanning.experience(self.worker, {"scope": "owner", "id": "x"}, "output")
        )

    async def test_wrong_target_and_repeated_failed_method(self):
        self.commands = [PLAN, FIX, write(main=ENTRY + "\n"), FIX, write(sums=GOOD)]
        self.assertEqual(await self.run_job(self.job()), "completed")
        a, b = self.events("project_replan")
        self.assertTrue(b["fallback"])
        self.assertNotEqual(a["strategy"], b["strategy"])

    async def test_bad_plan_does_not_change_modules(self):
        self.commands = [PLAN, ("plan_fix", {**FIX[1], "targets": ["../bad.py"]}), write(sums=GOOD)]
        self.assertEqual(await self.run_job(self.job()), "completed")
        self.assertTrue(self.events("project_replan")[0]["fallback"])
        self.assertEqual(set(self.sent[-1]["repair_plan"]["targets"]), {"main.py", "sums.py"})

    async def test_blind_failure_never_reaches_replanner(self):
        original = self.run_guest

        def blind(ctx, *, state, config):
            if state["cases"] == CASES:
                return {"passed": 3, "failures": []}
            if state["files"]["sums.py"] == BAD:
                return {"passed": 0, "failures": ["99101 private"]}
            return original(ctx, state=state, config=config)

        self.run_guest = blind
        self.commands = [PLAN, FIX, write(sums=GOOD)]
        self.assertEqual(await self.run_job(self.job(hidden=True)), "completed")
        self.assertNotIn("99101", str(self.sent))
        self.assertEqual(self.events("project_replan")[0]["category"], "holdout")

    async def test_reference_never_sees_candidate_and_filters_bad_arithmetic(self):
        self.worker.independent_review = True
        extra = HIDDEN + [{"input": [20], "expected": 21}]
        self.commands = [
            PLAN,
            ("design_checks", {"cases_json": json.dumps(extra)}),
            ("reference_solver", {"source": "def solve(x):return sum(x)"}),
            FIX,
            write(sums=GOOD),
        ]
        original = self.run_guest

        def reference(ctx, *, state, config):
            if len(state["files"]) == 1:
                return {"passed": 3, "failures": [] if state["cases"] == CASES else [{"case": 4}]}
            return original(ctx, state=state, config=config)

        self.run_guest = reference
        self.assertEqual(await self.run_job(self.job()), "completed")
        self.assertNotIn("files", self.sent[2])
        self.assertNotIn("99101", str(self.sent))
        self.assertEqual(self.events("project_verified")[0]["holdout"], 3)

    async def test_recover_replan_once_and_preserve_steps(self):
        job = self.job()
        self.commands = [PLAN, FIX, write(sums=GOOD)]
        save = Journal.save

        def stop(journal, state, busy=False):
            save(journal, state, busy)
            if not busy and state["stage"] == "replan":
                raise StopProcess

        with patch.object(Journal, "save", stop), self.assertRaises(StopProcess):
            await self.run_job(job)
        self.assertEqual(self.store.recover(), 1)
        self.assertEqual(await self.run_job(self.store.claim()), "completed")
        with self.store.db() as db:
            data = json.loads(db.execute("SELECT data FROM project_runs").fetchone()[0])
        self.assertEqual((data["steps"], data["runs"]), (6, 2))
        self.assertEqual(len(self.events("project_replan")), 1)

    async def test_temporary_inference_retry_does_not_repeat_guest(self):
        self.commands = [PLAN, TransientDecision(), FIX, write(sums=GOOD)]
        with patch("bluefish_agent.solver.project.runner.asyncio.sleep"):
            self.assertEqual(await self.run_job(self.job()), "completed")
        self.assertEqual(self.events("project_verified")[0]["runs"], 2)
        self.assertEqual(self.events("project_retry"), [{"stage": "replan", "attempt": 1}])

    async def test_retry_limit(self):
        self.commands = [TransientDecision()] * 3
        with patch("bluefish_agent.solver.project.runner.asyncio.sleep"):
            self.assertEqual(await self.run_job(self.job()), "failed")
        self.assertEqual(len(self.events("project_retry")), 2)
        self.assertFalse(self.events("project_verified"))

    def test_only_recoverable_status_retries(self):
        for code, kind in [
            (401, DecisionError),
            (403, DecisionError),
            (429, TransientDecision),
            (503, TransientDecision),
        ]:
            with patch("urllib.request.build_opener") as opener:
                opener.return_value.open.side_effect = HTTPError("", code, "", {}, None)
                with self.assertRaises(DecisionError) as exc:
                    request_tool(
                        {"base_url": "https://example.invalid", "api_key": "fake"}, "test", {}, []
                    )
                self.assertIs(type(exc.exception), kind)
