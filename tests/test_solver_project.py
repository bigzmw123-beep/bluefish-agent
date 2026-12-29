"""Native engineering protocol, frozen expectations and durable reentry."""

import json
import os
import tempfile
import unittest
import zipfile
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from bluefish_agent.assistant import JobStore
from bluefish_agent.solver import Solver, builtin_tools
from bluefish_agent.solver.docker_tool import DockerConfig
from bluefish_agent.solver.project.checkpoint import Journal
from bluefish_agent.solver.project.contract import cases, module_name
from bluefish_agent.solver.project.testing import equal, run
from bluefish_agent.solver.routing import RoutedExecutor
from bluefish_agent.task_context import save_input
from bluefish_agent.task_intake import resolve

CONFIG = DockerConfig("sha256:" + "4" * 64)
GOAL = "【工程执行】计算列表之和"
CASES = [dict(input=x, expected=sum(x)) for x in ([], [11], [-10, 20])]
PLAN = (
    "plan_project",
    dict(
        description="求和",
        modules=[dict(name="main.py", purpose="入口"), dict(name="sums.py", purpose="求和")],
    ),
)
ENTRY = "from sums import compute\ndef solve(data):return compute(data)"
GOOD = "def compute(values):return sum(values)"
BAD = "def compute(values):return 0"


def write(**kwargs):
    return "write_modules", dict(files=[dict(name=k + ".py", source=v) for k, v in kwargs.items()])


class StopProcess(BaseException):
    pass


class Checks(unittest.TestCase):
    def test_unsafe_names(self):
        for name in (
            "../x.py",
            "lib/other.py",
            "CON.py",
            "os.py",
            "test_project.py",
            "sitecustomize.py",
            "cli.py",
            "a.exe",
            "aux.py",
            "test_more.py",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                module_name(name)

    def test_require_real_cases(self):
        for value in (
            [],
            CASES[:1],
            CASES + CASES,
            [1, 2, 3],
            CASES + [dict(input=7, expected=1, ignore=True)],
        ):
            with self.assertRaises(ValueError):
                cases(value)
        self.assertFalse(equal(True, 1))
        self.assertTrue(equal({"x": [0.1 + 0.2]}, {"x": [0.3]}))
        self.assertFalse(equal([1], [1, 2]))

    def test_expected_values_never_passed_to_guest(self):
        state = dict(files={"main.py": ENTRY, "sums.py": GOOD}, cases=CASES)
        with patch(
            "bluefish_agent.solver.project.testing._isolated",
            return_value={
                "result": [{"actual": False}, {"actual": 11}, {"actual": 10}],
                "tests_passed": 999,
            },
        ) as launch:
            checked = run(None, state=state, config=CONFIG)
            self.assertEqual(checked["passed"], 2)
            self.assertEqual(set(json.loads(launch.call_args.args[2])), {"files", "inputs"})
            self.assertTrue(launch.call_args.kwargs["project"])


@unittest.skipUnless(find_spec("jsonschema"), "solver extra")
class Projects(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = JobStore(self.root / "db")
        self.work = self.root / "jobs"
        self.config = CONFIG
        self.actions = []
        self.stages = []

    def job(self, key="first", goal=GOAL, scope="owner", parent="", with_input=True):
        ids = (
            [save_input(self.store, scope, "cases.json", json.dumps(CASES).encode())["id"]]
            if with_input
            else []
        )
        self.store.create(scope, key, goal, input_ids=ids, parent_id=parent, executor="computer")
        return self.store.claim()

    def router(self):
        async def choose(packet, schemas):
            self.stages.append(packet["stage"])
            return self.actions.pop(0)

        solver = Solver(
            self.store, self.work, choose, builtin_tools, docker=self.config, channel="local"
        )
        return RoutedExecutor(self.store, None, solver)

    def final(self, job):
        return self.store.get(job["id"], job["scope"])

    @staticmethod
    def fake(ctx, *, state, config):
        if state["files"].get("sums.py") == GOOD:
            return {"passed": 3, "failures": []}
        return {"passed": 1, "failures": [{"case": 2, "observed": 0}]}

    async def test_verified_archive_and_event_idempotency(self):
        job = self.job()
        self.actions = [PLAN, write(main=ENTRY), write(sums=BAD), write(sums=GOOD)]
        with patch("bluefish_agent.solver.project.testing.run", side_effect=self.fake):
            await self.router().run_job(job)
            await self.router().run_job(job)
        final = self.final(job)
        self.assertEqual(final["state"], "completed")
        self.assertEqual(self.stages, ["plan", "write", "write", "repair"])
        self.assertEqual(len([e for e in final["notifications"] if e["kind"] == "file-0"]), 1)
        with zipfile.ZipFile(self.work / job["id"] / final["artifacts"][0]["relative_path"]) as z:
            self.assertEqual(z.read("main.py").decode(), ENTRY)
            self.assertEqual(z.read("sums.py").decode(), GOOD)
            self.assertEqual(json.loads(z.read("cases.json")), CASES)
            self.assertEqual(json.loads(z.read("verification.json"))["attempts"], 2)

    async def test_no_weakening_cases_and_no_partial_delivery(self):
        job = self.job()
        self.actions = [PLAN, write(main=ENTRY, sums=BAD)] + [write(test_project="pass")] * 3
        with patch("bluefish_agent.solver.project.testing.run", side_effect=self.fake):
            await self.router().run_job(job)
        self.assertEqual(self.final(job)["state"], "failed")
        self.assertFalse(self.final(job)["artifacts"])
        self.assertFalse((self.work / job["id"] / "outputs").exists())

    async def test_repair_ceiling(self):
        job = self.job()
        self.actions = [PLAN, write(main=ENTRY, sums=BAD)] + [
            write(sums=BAD + " " * i) for i in range(1, 5)
        ]
        with patch("bluefish_agent.solver.project.testing.run", side_effect=self.fake):
            await self.router().run_job(job)
        self.assertEqual(self.stages.count("repair"), 3)
        self.assertEqual(self.final(job)["state"], "failed")

    async def stop_at(self, job, stage, inflight=False):
        original = Journal.save

        def barrier(j, state, busy=False):
            original(j, state, busy)
            if busy == inflight and state["stage"] == stage:
                raise StopProcess

        with (
            patch.object(Journal, "save", barrier),
            patch("bluefish_agent.solver.project.testing.run", side_effect=self.fake),
            self.assertRaises(StopProcess),
        ):
            await self.router().run_job(job)
        self.store = JobStore(self.root / "db")
        self.store.recover()

    async def test_resumes_only_missing_file(self):
        job = self.job()
        self.actions = [PLAN, write(main=ENTRY), write(sums=GOOD)]
        original = Journal.save

        def barrier(j, state, busy=False):
            original(j, state, busy)
            if state["files"] and not busy:
                raise StopProcess

        with patch.object(Journal, "save", barrier), self.assertRaises(StopProcess):
            await self.router().run_job(job)
        self.store.recover()
        with (
            patch("bluefish_agent.solver.project.testing.run", side_effect=self.fake),
            patch("bluefish_agent.solver.project.contract.inputs", side_effect=AssertionError),
        ):
            await self.router().run_job(self.store.claim())
        self.assertEqual(self.final(job)["state"], "completed")
        self.assertEqual(self.stages, ["plan", "write", "write"])

    async def test_verified_recovery_does_not_retest(self):
        job = self.job()
        self.actions = [PLAN, write(main=ENTRY, sums=GOOD)]
        await self.stop_at(job, "verified")
        with patch("bluefish_agent.solver.project.testing.run", side_effect=AssertionError):
            await self.router().run_job(self.store.claim())
        self.assertEqual(self.final(job)["state"], "completed")

    async def test_no_automatic_retry_inflight_and_scoped_manual_resume(self):
        job = self.job()
        self.actions = [PLAN, write(main=ENTRY, sums=GOOD)]
        await self.stop_at(job, "test", True)
        self.assertEqual(self.final(job)["state"], "interrupted")
        self.assertIsNone(self.store.claim())
        goal = "【工程续办 " + job["id"] + "】"
        bad = self.job("other", goal, "other", with_input=False)
        await self.router().run_job(bad)
        self.assertEqual(self.final(bad)["state"], "failed")
        good = self.job("resume", goal, with_input=False)
        with patch("bluefish_agent.solver.project.testing.run", side_effect=self.fake):
            await self.router().run_job(good)
        self.assertEqual(self.final(good)["state"], "completed")
        self.assertEqual(self.stages, ["plan", "write"])

    async def test_invalid_manifest_is_not_recovered(self):
        job = self.job()
        self.actions = [PLAN]
        await self.stop_at(job, "write")
        with self.store.db() as db:
            db.execute("UPDATE project_runs SET data='{}'")
        await self.router().run_job(self.store.claim())
        self.assertEqual(self.final(job)["state"], "failed")
        self.assertFalse(self.final(job)["artifacts"])

    async def test_image_change_blocks_resume(self):
        job = self.job()
        self.actions = [PLAN]
        await self.stop_at(job, "write")
        self.config = DockerConfig("sha256:" + "a" * 64)
        await self.router().run_job(self.store.claim())
        self.assertIn("镜像", self.final(job)["error"])

    async def test_intake_does_not_link_fresh_project(self):
        self.assertEqual((await resolve(None, "x", "p", GOAL, None))["parent_id"], "")
        key = "abcde12345678901"
        self.assertEqual(
            (await resolve(None, "x", "p", "【工程续办 " + key + "】", None))["parent_id"], key
        )

    @unittest.skipUnless(os.environ.get("BLUEFISH_DOCKER_TEST_IMAGE_ID"), "local image required")
    async def test_real_container_import_and_repair(self):
        self.config = DockerConfig(os.environ["BLUEFISH_DOCKER_TEST_IMAGE_ID"])
        job = self.job()
        self.actions = [PLAN, write(main=ENTRY, sums=BAD), write(sums=GOOD)]
        await self.router().run_job(job)
        self.assertEqual(self.stages, ["plan", "write", "repair"])
        self.assertEqual(self.final(job)["state"], "completed")
