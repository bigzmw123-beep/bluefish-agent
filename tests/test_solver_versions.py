"""Project lineage, real Git storage, scoped lookups and blind regressions."""

from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from bluefish_agent.assistant import JobStore
from bluefish_agent.solver import Solver, builtin_tools
from bluefish_agent.solver.project import code_index, versions, contract, testing
from bluefish_agent.solver.project.snapshots import snapshot
from bluefish_agent.solver.routing import RoutedExecutor
from bluefish_agent.task_intake import compact, resolve
from test_solver_project import PLAN, CASES, ENTRY, GOOD, CONFIG, write

NEW = [{"input": {"n": n}, "expected": n} for n in [0, 10, 12]]
SOURCE = "def compute(v):return sum(v) if isinstance(v,list) else v['n']"


class CodeTests(unittest.TestCase):
    def test_symbol_and_dependency_index_never_executes_source(self):
        files = {
            "main.py": ENTRY,
            "sums.py": GOOD,
            "extra.py": "raise SystemExit(1)",
            "bad.py": "def !",
        }
        index = code_index.build(files)
        self.assertEqual(index["main.py"]["imports"], ["sums.py"])
        self.assertEqual(index["sums.py"]["symbols"], ["compute"])
        self.assertFalse(index["bad.py"]["symbols"])
        state = dict(
            files=files,
            stage="write",
            modules={},
            goal="修改 sums.py",
            repairs=0,
            errors=0,
            feedback="",
        )
        self.assertEqual(set(code_index.relevant(state, index)), {"main.py", "sums.py"})
        state.update(stage="repair", repairs=2)
        self.assertEqual(code_index.relevant(state, index), files)

    def test_only_verified_fixes_create_scoped_advice(self):
        state = dict(
            stage="repair",
            repairs=1,
            diagnosis=dict(category="output"),
            repaired_modules=["sums.py"],
        )
        self.assertFalse(code_index.learned(state))
        state["stage"] = "verified"
        checks = code_index.learned(state)
        self.assertTrue(checks)
        state["skills"] = checks
        self.assertEqual(code_index.learned(state), checks)

    def test_generation_rejects_invented_exception_cases(self):
        rows = CASES + [dict(input="bad", expected="ValueError")]
        with self.assertRaises(ValueError):
            contract.generated_cases(rows)
        self.assertEqual(contract.cases(rows), rows)

    def test_no_test_weakening_or_cross_set_overlap(self):
        for public, hidden in [
            ([dict(input=[], expected=123)], []),
            ([dict(input=77, expected=2)], []),
            (NEW, [CASES[1]]),
            (CASES, []),
        ]:
            state = dict(
                iteration=True,
                regression=dict(cases=CASES, holdout=[dict(input=77, expected=2)]),
                cases=public,
                holdout=hidden,
            )
            with self.assertRaises(ValueError):
                versions.merge(state)
            self.assertNotIn("merged", state)
            self.assertEqual(state["cases"], public)

    def test_git_ref_is_idempotent_and_immutable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "工程 git"
            root.mkdir()
            key = "d" * 16
            first = snapshot(root, key, key, {"main.py": "# 成绩"})
            self.assertEqual(first, snapshot(root, key, key, {"main.py": "# 成绩"}))
            with self.assertRaises(ValueError):
                snapshot(root, key, key, {"main.py": "# changed"})


@unittest.skipUnless(find_spec("jsonschema"), "solver extra")
class Versions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "验收"
        self.store = JobStore(self.root / "db")
        self.actions = []
        self.sent = []
        self.runs = []
        self.count = 0

    async def submit(
        self, goal, parent="", scope="owner", project="p", channel="local", reject=False
    ):
        async def choose(packet, schemas):
            self.sent.append(json.loads(json.dumps(packet)))
            return self.actions.pop(0)

        def test(ctx, *, state, config):
            self.runs.append(state["cases"])
            if reject:
                return dict(passed=0, failures=["error"])
            return dict(passed=len(state["cases"]), failures=[])

        self.count += 1
        self.store.create(
            scope, str(self.count), goal, parent_id=parent, project_id=project, executor="computer"
        )
        job = self.store.claim()
        worker = Solver(
            self.store, self.root / "work", choose, builtin_tools, docker=CONFIG, channel=channel
        )
        with patch("bluefish_agent.solver.project.testing.run", side_effect=test):
            await RoutedExecutor(self.store, None, worker).run_job(job)
        return self.store.get(job["id"], scope)

    async def first(self):
        self.actions = [
            ("plan_project", dict(**PLAN[1], cases_json=json.dumps(CASES))),
            write(main=ENTRY, sums=GOOD),
        ]
        job = await self.submit("【工程执行】列表求和")
        self.assertEqual(job["state"], "completed", job["error"])
        return job["id"]

    def archive(self, key):
        with zipfile.ZipFile(self.root / "work" / key / "outputs" / "project.zip") as z:
            return json.loads(z.read("verification.json")), z.read("sums.py")

    async def test_iteration_and_rollback_do_not_rewrite_history(self):
        first = await self.first()
        original = self.archive(first)
        self.store = JobStore(self.root / "db")
        self.actions = [
            ("plan_project", dict(**PLAN[1], edit=["sums.py"], cases_json=json.dumps(NEW))),
            write(sums=SOURCE),
        ]
        second = await self.submit("继续，输入也支持对象，直接返回 n", first)
        self.assertEqual(second["state"], "completed", second["error"])
        self.assertEqual(self.sent[-2]["files"], {})
        self.assertIn("index", self.sent[-2])
        self.assertEqual(self.runs[-1], CASES + NEW)
        v2 = self.archive(second["id"])[0]["version"]
        self.assertEqual(v2["number"], 2)
        self.assertEqual(v2["changes"][0]["module"], "sums.py")
        git = self.store.directory / "versions" / (first + ".git")
        parent = subprocess.check_output(
            ["git", "-C", str(git), "rev-parse", v2["commit"] + "^"],
            text=True,
            env={k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")},
        ).strip()
        self.assertEqual(parent, original[0]["version"]["commit"])
        calls = len(self.sent)
        rollback = await self.submit("【工程回滚 " + first + "】", second["id"])
        self.assertEqual(rollback["state"], "completed", rollback["error"])
        v3, code = self.archive(rollback["id"])
        self.assertEqual(code, original[1])
        self.assertEqual(v3["version"]["number"], 3)
        self.assertEqual(v3["version"]["restored_from"], first)
        self.assertEqual(self.archive(first), original)
        self.assertEqual(self.archive(second["id"])[1], SOURCE.encode())
        hist = await self.submit("【工程历史 " + rollback["id"] + "】")
        for key in (first, second["id"], rollback["id"]):
            self.assertIn(key, compact(hist))
        self.assertEqual(len(self.sent), calls)
        self.assertEqual(self.runs[-1], CASES)

    async def test_other_owner_channel_project_or_unrelated_revision_blocked(self):
        key = await self.first()
        other = await self.first()
        calls = len(self.sent)
        for kw in [
            dict(scope="else"),
            dict(project="else"),
            dict(channel="qq"),
            dict(parent=other),
        ]:
            failed = await self.submit("【工程回滚 " + key + "】", **kw)
            self.assertEqual(failed["state"], "failed")
            self.assertFalse(failed["artifacts"])
        self.assertEqual(len(self.sent), calls)

    async def test_restore_failure_never_calls_model(self):
        key = await self.first()
        calls = len(self.sent)
        result = await self.submit("【工程回滚 " + key + "】", reject=True)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(calls, len(self.sent))
        self.assertFalse(result["artifacts"])

    async def test_corruption_blocks_reuse(self):
        key = await self.first()
        with self.store.db() as db:
            db.execute("UPDATE project_runs SET data='{}' WHERE job=?", (key,))
        result = await self.submit("【工程迭代 " + key + "】再加一个工具")
        self.assertEqual(result["state"], "failed")
        self.assertFalse(result["artifacts"])

    async def test_batch_indices_and_partial_failure(self):
        worker = Solver(self.store, self.root / "work", None, builtin_tools, docker=CONFIG)
        from unittest.mock import AsyncMock

        worker.ensure_running = lambda job: None
        worker.run_container = AsyncMock(
            side_effect=[{"passed": 12, "failures": []}, {"passed": 0, "failures": [{"case": 1}]}]
        )
        result = await testing.check(worker, {}, {}, list(range(13)))
        self.assertEqual(result, {"passed": 12, "failures": [{"case": 13}]})

    async def test_explicit_intake_skips_model(self):
        key = "c" * 16
        for tag in ("迭代", "回滚", "历史"):
            result = await resolve(None, "owner", "p", "【工程" + tag + " " + key + "】", None)
            self.assertEqual(result["parent_id"], key)
