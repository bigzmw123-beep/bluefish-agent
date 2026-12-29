"""Real SQLite, resource locks and coordinator. No external services."""

import asyncio
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock

from bluefish_agent.agent_core.scheduling import Scheduler
from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install
from bluefish_agent.solver.docker_tool import DockerConfig
from bluefish_agent.solver.routing import select


class QueueTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = JobStore(self.root / "db")
        self.work = self.root / "work"
        self.core = AssistantCore(self.store, Conversations(self.store, self.work))
        self.desktop = AsyncMock()
        self.core.register("dsh_desktop", self.desktop)
        self.router = install(self.core, self.work, {"api_key": "fake"}, "test", "unit")
        self.router.solver.docker = DockerConfig("sha256:" + "1" * 64)

    def add(self, key, task="计算1+1，输出 out.json", project="", priority=0):
        return self.store.create(
            "scope",
            key,
            task,
            project_id=project or key,
            executor="computer",
            schedule={"priority": priority},
        )

    async def test_slots_priority_project_cancel_and_live_recovery(self):
        first = self.add("1", project="busy", priority=10)
        blocked = self.add("2", project="busy", priority=9)
        third = self.add("3")
        fourth = self.add("4", "【DSH】处理桌面项目")
        fifth = self.add("5", "【DSH】另一个项目")
        sixth = self.add("6", priority=5)
        started = []
        done = asyncio.Event()

        async def run(job):
            started.append(job["id"])
            await done.wait()
            self.store.finish(job["id"], "completed", "ok")

        self.desktop.run_job.side_effect = run
        self.router.solver.run_job = run
        workers = [asyncio.create_task(self.core.run_once()) for _ in range(3)]
        try:
            await asyncio.sleep(0.05)
            self.assertEqual(started, [first["id"], sixth["id"], fourth["id"]])
            self.assertFalse(await self.core.run_once())
            self.assertIsNone(self.store.claim())
            self.assertEqual(JobStore(self.root / "db").recover(), 0)
            self.store.cancel(first["id"], "scope")
            self.assertFalse(await self.core.run_once())
        finally:
            done.set()
            await asyncio.gather(*workers)
        self.assertEqual(self.store.get(first["id"], "scope")["state"], "cancelled")
        for job in (blocked, third, fifth):
            self.assertTrue(await self.core.run_once())
            self.assertEqual(started[-1], job["id"])
        self.assertFalse(self.core.active)

    def test_channel_locks_priority_and_no_starvation_of_free_lane(self):
        other = JobStore(self.root / "other")
        lanes = self.router.lanes
        second = Scheduler(other, lanes, self.core.scheduler.shared)
        self.add("1", "【DSH】执行")
        other.create("b", "2", "【DSH】操作", executor="computer")
        candidate = other.create("b", "3", "汇总123，输出 out.md", executor="computer")
        with self.core.scheduler.lease() as one:
            self.assertIsNotNone(self.store.claim(one))
            with second.lease() as two:
                self.assertEqual(other.claim(two)["id"], candidate["id"])
                self.assertEqual(other.recover(), 0)
        self.assertEqual(other.recover(), 1)
        self.assertEqual(self.store.recover(), 1)

    def test_real_child_cannot_take_desktop_while_parent_owns_it(self):
        self.add("one", "【DSH】执行")
        script = """from bluefish_agent.assistant import JobStore
from bluefish_agent.agent_core.scheduling import Scheduler
from pathlib import Path
import sys
store=JobStore(Path(sys.argv[1])/"child")
scheduler=Scheduler(store,lambda row,spec:("desktop",),sys.argv[2])
store.create("child","task","test")
with scheduler.lease() as lease:
    print(bool(store.claim(lease)))
"""

        def probe():
            return subprocess.run(
                [sys.executable, "-c", script, str(self.root), str(self.core.scheduler.shared)],
                check=True,
                timeout=15,
                capture_output=True,
                text=True,
            ).stdout.strip()

        with self.core.scheduler.lease() as one:
            self.assertIsNotNone(self.store.claim(one))
            self.assertEqual(probe(), "False")
        self.assertEqual(probe(), "True")

    def test_project_route_boundaries(self):
        goal = "写一个三模块 Python 成绩分析工具，输入整数列表，计算平均分和最高分，附测试。"
        self.assertEqual(select(goal, {}, [])[0], "project")
        for extra in (
            "【DSH】",
            "仓库",
            "读取文件",
            "依赖 pandas ",
            "详细设计",
            "部署",
            "只解释",
            "禁用 Docker ",
        ):
            with self.subTest(extra=extra):
                self.assertEqual(select(extra + goal, {}, [])[0], "dsh")
        self.assertEqual(select(goal, {"parent_id": "p"}, [])[0], "dsh")
        self.assertEqual(select(goal, {}, [], attached=True)[0], "dsh")
        self.assertEqual(select(goal, {}, [{"name": "data.xls"}])[0], "dsh")
        self.assertNotEqual(select(goal, {}, [], engineering=False)[0], "project")

    @unittest.skipUnless(find_spec("jsonschema"), "solver extra")
    async def test_only_ambiguous_goals_use_classifier(self):
        self.add("1", "写一个 Python 小工具，输入整数列表，返回总和")
        self.router.solver.choose = AsyncMock(
            return_value=("classify_project", dict(route="project", confidence=0.98))
        )

        async def run(job, engineering=False):
            self.assertTrue(engineering)
            self.store.finish(job["id"], "completed", "ok")

        self.router.solver.run_job = run
        await self.core.run_once()
        self.router.solver.choose.assert_awaited_once()
        self.desktop.run_job.assert_not_awaited()
        self.assertEqual(self.store.list()[0]["state"], "completed")

    @unittest.skipUnless(find_spec("jsonschema"), "solver extra")
    async def test_usage_budget_stops_before_next_call(self):
        job = self.add("1")
        worker = self.router.solver
        worker.file_tokens = 99
        with worker.metrics.bind(
            account="scope",
            principal="scope",
            parent=job["id"],
            agent="solver",
            source="solver_http",
        ) as span:
            span.start("test", "test", 10)
            span.finish("completed", {"total_tokens": 99})
        worker.choose = AsyncMock()
        await self.core.run_once()
        worker.choose.assert_not_called()
        self.assertEqual(self.store.get(job["id"], "scope")["state"], "failed")
        with self.store.db() as db:
            data = db.execute(
                "SELECT text FROM task_timeline WHERE kind='solver_failure'"
            ).fetchone()[0]
        self.assertEqual(json.loads(data)["category"], "budget")
