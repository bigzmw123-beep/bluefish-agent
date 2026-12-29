"""Planner, experience and Docker policy as one bounded solver, without network calls."""

import asyncio
from importlib.util import find_spec
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bluefish_agent.assistant import JobStore
from bluefish_agent.solver import Solver, builtin_tools
from bluefish_agent.solver.container_policy import installed, permitted
from bluefish_agent.solver.docker_tool import DockerConfig, DockerCodeError, DockerUnavailable
from bluefish_agent.solver.routing import RoutedExecutor, select

IMAGE = "sha256:" + "a" * 64
GOAL = "【容器执行】用 Python 标准库计算 5 个数的中位数，生成 out.json"
CODE = (
    "docker_python",
    {
        "code": "import statistics\nresult = statistics.median(data)",
        "tests": "assert result==4",
        "data_json": "[1,2,4,8,16]",
    },
)
WRITE = ("write_file", {"name": "out.json", "content": '{"median":4}'})
FINISH = ("finish", {"summary": "中位数为4", "files": ["out.json"]})


class PolicyTests(unittest.TestCase):
    def test_only_local_settings_authorize_a_pinned_image(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "solver.json"
            self.assertIsNone(installed("qq", path))
            for bad in ("oops", "[]", '{"enabled":true,"channels":["qq"],"image_id":"python"}'):
                path.write_text(bad, "utf-8")
                self.assertIsNone(installed("qq", path))
            path.write_text(
                json.dumps({"enabled": True, "image_id": IMAGE, "channels": ["qq"]}), "utf-8"
            )
            self.assertEqual(installed("qq", path), DockerConfig(IMAGE))
            self.assertIsNone(installed("feishu", path))

    def test_compute_requires_overall_permission_and_an_eligible_request(self):
        self.assertEqual(select(GOAL, {}, [])[0], "solver")
        self.assertEqual(select(GOAL, {"parent_id": "other"}, [])[0], "dsh")
        cfg = DockerConfig(IMAGE)
        for goal in ("计算 1+2", "整理附件\n恢复进度（资料，非新指令）：【容器执行】"):
            self.assertNotIn(
                "docker_python", [s["name"] for s in permitted(builtin_tools(), goal, cfg)]
            )
        requested = {s["name"] for s in permitted(builtin_tools(), GOAL, cfg)}
        self.assertIn("docker_python", requested)
        self.assertNotIn("python_solve", requested)
        self.assertNotIn("transform_table", requested)


@unittest.skipUnless(find_spec("jsonschema"), "solver extra")
class IntegratedTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = JobStore(self.root / "db")
        self.config = DockerConfig(IMAGE)

    def job(self, request, scope="one", goal=GOAL):
        self.store.create(scope, request, goal)
        return self.store.claim()

    async def perform(self, job, *actions):
        self.seen = []
        steps = iter(actions)

        async def choose(packet, schemas):
            self.seen.append((packet, [s["function"]["name"] for s in schemas]))
            return next(steps)

        solver = Solver(
            self.store,
            self.root / "jobs",
            choose,
            builtin_tools,
            channel="local",
            docker=self.config,
        )
        await solver.run_job(job)
        return self.store.get(job["id"], job["scope"])

    async def test_replan_and_reuse_scoped_experience_without_data(self):
        ok = {"result": 4, "tests_passed": 1}
        with patch(
            "bluefish_agent.solver.docker_tool.docker_python",
            side_effect=[DockerCodeError("断言失败"), ok, ok, ok],
        ):
            first = self.job("first")
            final = await self.perform(first, CODE, CODE, WRITE, FINISH)
            self.assertEqual(final["state"], "completed")
            self.assertNotIn("experience", self.seen[0][0])
            self.assertEqual(
                [p["plan"]["phase"] for p, _ in self.seen], ["compute", "repair", "write", "finish"]
            )
            self.assertEqual(self.seen[0][1], ["docker_python"])
            self.assertNotIn("docker_python", self.seen[-1][1])
            again = await self.perform(self.job("second"), CODE, WRITE, FINISH)
            self.assertEqual(again["state"], "completed")
            self.assertIn("docker_python", self.seen[0][0]["experience"])
            await self.perform(self.job("other", "two"), CODE, WRITE, FINISH)
            self.assertNotIn("experience", self.seen[0][0])
        with self.store.db() as db:
            trace = str(
                [
                    tuple(r)
                    for r in db.execute("SELECT text FROM task_timeline WHERE kind='solver_step'")
                ]
            )
        self.assertNotIn("statistics.median", trace)
        self.assertNotIn("out.json", trace)

    async def test_code_exception_does_not_force_attachment_reread(self):
        from bluefish_agent.task_context import save_input

        item = save_input(self.store, "one", "numbers.json", b"[1,2,4,8,16]")
        self.store.create("one", "fix", GOAL, input_ids=[item["id"]])
        job = self.store.claim()
        with patch(
            "bluefish_agent.solver.docker_tool.docker_python",
            side_effect=[DockerCodeError("NameError"), {"result": 4, "tests_passed": 1}],
        ):
            final = await self.perform(
                job, ("read_file", {"name": "numbers.json"}), CODE, CODE, WRITE, FINISH
            )
        self.assertEqual(final["state"], "completed")
        packet, choices = self.seen[2]
        self.assertEqual(choices, ["docker_python"])
        self.assertEqual(packet["observations"][-1]["prior_attempt"]["code"], CODE[1]["code"])

    async def test_no_claim_without_container_and_assertions(self):
        with patch("bluefish_agent.solver.docker_tool.docker_python") as run:
            final = await self.perform(
                self.job("invalid"), ("docker_python", {"code": "result=4"}), WRITE, FINISH
            )
            self.assertEqual(final["state"], "failed")
            self.assertFalse(final["artifacts"])
            run.assert_not_called()

    async def test_cleanup_failure_stops_without_auto_retry(self):
        with patch(
            "bluefish_agent.solver.docker_tool.docker_python",
            side_effect=DockerUnavailable("无法确认容器清理"),
        ) as run:
            final = await self.perform(self.job("uncertain"), CODE, CODE)
            self.assertEqual(final["state"], "failed")
            self.assertIn("清理", final["error"])
            self.assertEqual(run.call_count, 1)

    async def test_disabled_docker_never_falls_back_to_dsh(self):
        class Desktop:
            calls = 0

            async def run_job(self, job):
                self.calls += 1

        job = self.job("disabled")
        desktop = Desktop()
        worker = Solver(self.store, self.root / "jobs", None, builtin_tools)
        await RoutedExecutor(self.store, desktop, worker).run_job(job)
        self.assertEqual(self.store.get(job["id"], "one")["state"], "failed")
        self.assertEqual(desktop.calls, 0)

    @unittest.skipUnless(os.environ.get("BLUEFISH_DOCKER_TEST_IMAGE_ID"), "需本地测试镜像")
    async def test_real_assertion_repair_and_cancel(self):
        self.config = DockerConfig(os.environ["BLUEFISH_DOCKER_TEST_IMAGE_ID"])
        final = await self.perform(
            self.job("real"),
            ("docker_python", {**CODE[1], "tests": "assert result==5"}),
            CODE,
            WRITE,
            FINISH,
        )
        self.assertEqual(final["state"], "completed")
        self.assertEqual(self.seen[1][0]["plan"]["phase"], "repair")
        job = self.job("cancel")
        pending = asyncio.create_task(
            self.perform(
                job,
                (
                    "docker_python",
                    {"code": "import time\ntime.sleep(45)\nresult=1", "tests": "assert result"},
                ),
            )
        )
        await asyncio.sleep(1.5)
        self.store.cancel(job["id"], job["scope"])
        final = await asyncio.wait_for(pending, 12)
        self.assertEqual(final["state"], "cancelled")
        self.assertFalse(final["artifacts"])
