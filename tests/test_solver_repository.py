"""Offline repository isolation, repair and delivery checks."""

import hashlib
import json
import shutil
import tempfile
import unittest
import zipfile
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

from bluefish_agent.assistant import JobStore
from bluefish_agent.agent_core.checkpoints import Checkpoint
from bluefish_agent.repository_delivery import Repositories
from bluefish_agent.solver import RoutedExecutor, Solver, builtin_tools
from bluefish_agent.solver.docker_tool import DockerConfig
from bluefish_agent.solver.repository import RepoError, index, runner, snapshot, testing
from bluefish_agent.solver.routing import select
from bluefish_agent.workflows.computer import detect

GOAL = "【仓库修复】修复代码，运行单元测试 tests/test_shop.py"
SOURCE = "def price(n):\n    return n + 1\n"
TEST = "from shop import price\nimport unittest\nclass Check(unittest.TestCase):\n    def test_price(self): self.assertEqual(price(2),2)\n"


def edit(after, path="shop.py"):
    return "edit_python", {"edits": [{"path": path, "before": "n + 1", "after": after}]}


class Boundaries(unittest.TestCase):
    def test_route_is_explicit_and_never_infers_dsh(self):
        self.assertEqual(select(GOAL, {}, [], attached=False)[0], "repository")
        self.assertEqual(select("修复仓库", {}, [], attached=True)[0], "dsh")
        self.assertFalse(detect(GOAL))

    def test_precise_selection(self):
        files = {"shop.py": SOURCE, "tests/test_shop.py": TEST, "random.py": "def other():return 0"}
        tests = index.suites(GOAL, files)
        self.assertEqual(tests, ["tests/test_shop.py"])
        self.assertEqual(index.select(files, "修复", tests, ""), {"shop.py": SOURCE})
        with self.assertRaises(RepoError):
            index.suites("test_missing.py", files)
        with self.assertRaises(RepoError):
            index.suites("", {f"test_{i}.py": "x" for i in range(13)})

    def test_edits_must_be_exact_unique_and_non_test(self):
        for name, source, after in (
            ("test_shop.py", SOURCE, "n"),
            ("shop.py", SOURCE * 2, "n"),
            ("shop.py", SOURCE, "!invalid"),
            ("shop.py", SOURCE, "n + 1"),
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                runner.apply({name: source}, edit(after, name)[1]["edits"])

    def test_secret_gate(self):
        with self.assertRaises(RepoError):
            runner.safe({"data": "redacted"}, ["redacted"])
        with self.assertRaises(RepoError):
            runner.safe("sk-" + "a" * 30, [])

    def test_skipped_report_fails(self):
        with (
            patch.object(testing, "_isolated", return_value={"result": {"skipped": 1, "total": 1}}),
            self.assertRaises(RepoError),
        ):
            testing.run(None, files={}, tests=[], config=None)


@unittest.skipUnless(shutil.which("git") and find_spec("jsonschema"), "git and solver extra")
class RepositoryJobs(unittest.IsolatedAsyncioTestCase):
    async def crash_at(self, stage, busy=False):
        class Stopped(BaseException):
            pass

        save = Checkpoint.save

        def stop(journal, data, busy=False):
            save(journal, data, busy=busy)
            if (data["stage"], busy) == when:
                raise Stopped()

        when = stage, busy
        self.actions = [edit("n")]
        with patch.object(Checkpoint, "save", stop), self.assertRaises(Stopped):
            await self.submit()
        self.assertEqual(self.store.recover(), 1)
        return self.store.list()[0]

    async def test_restart_after_candidate_preserves_docker_and_model_work(self):
        job = await self.crash_at("test")
        self.assertEqual(job["state"], "queued")
        with patch.object(testing, "run", side_effect=self.run_guest):
            await self.router.run_job(self.store.claim())
        self.assertEqual(self.calls, 2)
        self.assertEqual(len(self.packets), 1)
        self.assertEqual(self.store.get(job["id"], "owner")["state"], "completed")

    async def test_unknown_container_is_never_replayed(self):
        job = await self.crash_at("test", True)
        self.assertEqual(job["state"], "interrupted")
        self.assertIsNone(self.store.claim())

    async def test_changed_image_blocks_saved_patch(self):
        job = await self.crash_at("verified")
        self.solver.docker = DockerConfig("sha256:" + "2" * 64)
        await self.router.run_job(self.store.claim())
        self.assertEqual(self.store.get(job["id"], "owner")["state"], "failed")
        self.assertEqual(self.calls, 2)
        self.assertFalse((self.root / job["id"] / "outputs" / "changes.zip").exists())

    async def test_recover_after_archive_does_not_duplicate_receipt(self):
        class Stopped(BaseException):
            pass

        self.actions = [edit("n")]
        original = runner.deliver

        def stop(*args):
            original(*args)
            raise Stopped()

        with patch.object(runner, "deliver", stop), self.assertRaises(Stopped):
            await self.submit()
        self.assertEqual(self.store.recover(), 1)
        job = self.store.claim()
        await self.router.run_job(job)
        result = self.store.get(job["id"], "owner")
        self.assertEqual(result["state"], "completed", result["error"])
        self.assertEqual([e["kind"] for e in result["notifications"]].count("file-0"), 1)
        self.assertEqual(len(self.packets), 1)
        self.assertEqual(self.calls, 2)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source = self.base / "source"
        self.source.mkdir()
        self.store = JobStore(self.base / "db")
        self.root = self.base / "jobs"
        self.repos = Repositories(self.store, self.root)
        for name, source in {
            "shop.py": SOURCE,
            "tests/test_shop.py": TEST,
            ".env": "private",
            "credentials.py": "key='private'",
        }.items():
            path = self.source / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(source.encode())
        snapshot.git(self.source, "init", "--template=")
        snapshot.git(self.source, "add", ".")
        snapshot.git(
            self.source,
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "base",
        )
        self.record = self.repos.prepare("owner", "p", self.source)
        self.copy = Path(self.record["repository"])
        self.actions = []
        self.packets = []
        self.calls = 0
        self.changed_ids = False
        self.solver = Solver(
            self.store,
            self.root,
            self.choose,
            builtin_tools,
            channel="qq",
            docker=DockerConfig("sha256:" + "1" * 64),
        )
        self.router = RoutedExecutor(self.store, None, self.solver, self.repos.active)

    async def choose(self, packet, schemas):
        self.packets.append(packet)
        return self.actions.pop(0)

    def run_guest(self, ctx, *, files, tests, config):
        self.calls += 1
        self.assertEqual(set(files), {"shop.py", "tests/test_shop.py"})
        self.assertEqual(files["tests/test_shop.py"], TEST)
        ok = "return n\n" in files["shop.py"]
        return {
            "total": 1,
            "failed": int(not ok),
            "details": [] if ok else ["shop.py failed"],
            "ok": ok,
            "ids": "different" if ok and self.changed_ids else "same",
        }

    async def submit(self, scope="owner", project="p"):
        self.store.create(scope, "request", GOAL, project_id=project, executor="computer")
        job = self.store.claim()
        with patch.object(testing, "run", side_effect=self.run_guest):
            await self.router.run_job(job)
            await self.router.run_job(job)
        return self.store.get(job["id"], scope)

    async def test_reject_cross_scope(self):
        self.assertEqual((await self.submit("other"))["state"], "failed")
        self.assertEqual(self.calls, 0)

    async def test_reject_unbound_project(self):
        self.assertEqual((await self.submit(project="other"))["state"], "failed")
        self.assertEqual(self.calls, 0)

    async def test_dirty_copy_never_touched(self):
        (self.copy / "shop.py").write_bytes(b"changes")
        self.assertEqual((await self.submit())["state"], "failed")
        self.assertEqual((self.copy / "shop.py").read_bytes(), b"changes")
        self.assertEqual(self.calls, 0)

    async def test_fail_closed_without_container(self):
        self.solver.docker = None
        self.assertEqual((await self.submit())["state"], "failed")
        self.assertEqual(self.calls, 0)

    async def test_foreign_channel_disabled(self):
        self.solver.metrics.channel = "feishu"
        self.assertEqual((await self.submit())["state"], "failed")
        self.assertEqual(self.calls, 0)

    async def test_duplicate_and_wrong_scope_never_deliver(self):
        self.actions = [edit("n + 1"), edit("n", "tests/test_shop.py"), edit("n", "../wrong.py")]
        final = await self.submit()
        self.assertEqual(final["state"], "failed")
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.packets), 3)
        self.assertFalse(final["artifacts"])

    async def test_passed_baseline_never_edits(self):
        self.run_guest = lambda *args, **kwargs: {"total": 1, "failed": 0, "ok": True}
        job = await self.submit()
        self.assertEqual(job["state"], "completed")
        self.assertFalse(self.packets)
        self.assertFalse(job["artifacts"])

    async def test_reject_drift_after_tests(self):
        original = self.run_guest

        def modify(ctx, **kwargs):
            result = original(ctx, **kwargs)
            if result["ok"]:
                (self.copy / "shop.py").write_bytes(b"external change")
            return result

        self.actions = [edit("n")]
        self.run_guest = modify
        job = await self.submit()
        self.assertEqual(job["state"], "failed")
        self.assertFalse(job["artifacts"])
        self.assertEqual((self.copy / "shop.py").read_bytes(), b"external change")

    async def test_changed_ids_rejected(self):
        self.changed_ids = True
        self.actions = [edit("n")]
        final = await self.submit()
        self.assertEqual(final["state"], "failed")
        self.assertFalse(final["artifacts"])

    async def test_repair_retry_and_checked_patch(self):
        self.actions = [
            edit("n + 2"),
            ("edit_python", {"edits": [{"path": "shop.py", "before": "n + 2", "after": "n"}]}),
        ]
        final = await self.submit()
        self.assertEqual(final["state"], "completed", final["error"])
        self.assertEqual(self.calls, 3)
        self.assertEqual(self.packets[0]["mode"], "repository")
        self.assertNotIn("private", str(self.packets))
        self.assertFalse(self.repos.git(self.copy, "status", "--porcelain"))
        self.assertFalse(snapshot.git(self.source, "status", "--porcelain"))
        with zipfile.ZipFile(self.root / final["id"] / "outputs/changes.zip") as z:
            diff = z.read("changes.patch")
            report = json.loads(z.read("verification.json"))
        self.assertEqual(report["attempts"], 2)
        self.assertEqual(report["sha256"], hashlib.sha256(diff).hexdigest())
        snapshot.git(self.source, "apply", "--check", "-", body=diff)
        with self.store.db() as db:
            self.assertEqual(
                db.execute("select count(*) from events where kind='file-0'").fetchone()[0], 1
            )
