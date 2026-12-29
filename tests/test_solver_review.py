"""Developer visibility, oracle consensus, replay protection and delivery checks."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from bluefish_agent.assistant import JobStore
from bluefish_agent.solver import Solver, builtin_tools
from bluefish_agent.solver.docker_tool import DockerConfig
from bluefish_agent.solver.project.delivery import bundle
from bluefish_agent.solver.project.review import distinct, strategy
from bluefish_agent.task_context import save_input
from test_solver_project import PLAN, CASES, ENTRY, GOOD, write

HIDDEN = [{"input": [n], "expected": n} for n in (73381, -55031, 8021)]
RIGGED = "def compute(values):return sum(values) if sum(values)<1000 else 0"


@unittest.skipUnless(find_spec("jsonschema"), "solver extra")
class BlindReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = JobStore(self.root / "db")
        self.packets = []
        self.config = DockerConfig(
            os.environ.get("BLUEFISH_DOCKER_TEST_IMAGE_ID", "sha256:" + "b" * 64)
        )
        self.actions = []

    async def execute(self, hidden=None):
        async def choose(packet, schemas):
            self.packets.append(json.loads(json.dumps(packet)))
            return self.actions.pop(0)

        attachments = {"cases.json": CASES}
        if hidden is not None:
            attachments["holdout.json"] = hidden
        ids = [
            save_input(self.store, "scope", k, json.dumps(v).encode())["id"]
            for k, v in attachments.items()
        ]
        self.store.create("scope", "event", "【工程执行】求和", input_ids=ids)
        job = self.store.claim()
        worker = Solver(
            self.store,
            self.root / "work",
            choose,
            builtin_tools,
            docker=self.config,
            independent_review=True,
        )
        await worker.run_job(job)
        return self.store.get(job["id"], "scope")

    def snapshot(self):
        with self.store.db() as db:
            return json.loads(db.execute("SELECT data FROM project_runs").fetchone()[0])

    async def test_separate_review_disagreement_and_no_leak_to_author(self):
        proposed = CASES + HIDDEN + [{"input": [99], "expected": 100}] * 12
        self.actions = [
            PLAN,
            ("design_checks", dict(cases_json=json.dumps(proposed))),
            ("recompute", dict(outputs_json="[73381,-55031,8021,99]")),
            write(main=ENTRY, sums=RIGGED),
            write(sums=GOOD),
        ]

        def run(ctx, *, state, config):
            if state["cases"] == HIDDEN and state["files"]["sums.py"] == RIGGED:
                return {"passed": 1, "failures": [{"observed": "secret-diagnostic-73381"}]}
            return {"passed": 3, "failures": []}

        with patch("bluefish_agent.solver.project.testing.run", side_effect=run):
            job = await self.execute()
        self.assertEqual(job["state"], "completed", job["error"])
        for packet in self.packets:
            if packet["mode"] == "project":
                self.assertNotIn("73381", json.dumps(packet))
                self.assertNotIn("secret-diagnostic", json.dumps(packet))
            else:
                self.assertNotIn("files", packet)
                self.assertNotIn("feedback", packet)
        self.assertEqual(self.packets[-1]["diagnosis"]["category"], "holdout")
        state = self.snapshot()
        self.assertEqual(state["holdout"], HIDDEN)
        state["holdout"][0]["expected"] = 0
        with self.assertRaises(ValueError):
            bundle(state, ())

    async def test_invalid_oracle_never_releases_unchecked_code(self):
        self.actions = [PLAN] + [("design_checks", dict(cases_json=json.dumps(CASES)))] * 2
        result = await self.execute()
        self.assertEqual(result["state"], "failed")
        self.assertFalse(result["artifacts"])
        self.assertEqual(self.snapshot()["files"], {})

    async def test_failed_version_never_retested_and_no_private_diagnostic(self):
        self.actions = [PLAN, write(main=ENTRY, sums=RIGGED), write(sums=RIGGED + " ")] + [
            write(sums=RIGGED)
        ] * 3

        def run(ctx, *, state, config):
            if state["cases"] == HIDDEN:
                return {"passed": 0, "failures": ["sensitive"]}
            return {"passed": 3, "failures": []}

        with patch("bluefish_agent.solver.project.testing.run", side_effect=run) as runner:
            job = await self.execute(HIDDEN)
        self.assertEqual(runner.call_count, 4)
        self.assertEqual(job["state"], "failed")
        self.assertFalse(job["artifacts"])
        self.assertNotIn("sensitive", json.dumps(self.packets))
        self.assertEqual(self.packets[-1]["diagnosis"]["occurrences"], 2)

    def test_failure_classes_and_duplicate_inputs(self):
        with self.assertRaises(ValueError):
            distinct(CASES, [dict(input=[11.0], expected=111)])
        for name, expected in [
            ("SyntaxError", "load"),
            ("KeyError", "runtime"),
            ("wrong", "output"),
        ]:
            state = {}
            strategy(state, [name], False)
            self.assertEqual(state["diagnosis"]["category"], expected)

    @unittest.skipUnless(os.environ.get("BLUEFISH_DOCKER_TEST_IMAGE_ID"), "local image required")
    async def test_real_docker_holdout_detects_overfit(self):
        self.actions = [PLAN, write(main=ENTRY, sums=RIGGED), write(sums=GOOD)]
        job = await self.execute(HIDDEN)
        self.assertEqual(job["state"], "completed", job["error"])
        self.assertEqual(self.snapshot()["runs"], 2)
        self.assertEqual(self.packets[-1]["diagnosis"]["category"], "holdout")
        with zipfile.ZipFile(self.root / "work" / job["id"] / "outputs" / "project.zip") as z:
            self.assertEqual(json.loads(z.read("holdout.json")), HIDDEN)
            self.assertEqual(json.loads(z.read("verification.json"))["passed"], 6)
