"""Offline application-level tests with strict scripted decisions and real registered tools."""

import asyncio
import io
import json
import tempfile
import unittest
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import AsyncMock, patch

from bluefish_agent.agent_core.checkpoints import Checkpoint
from bluefish_agent.agent_core.model_telemetry import OBSERVER
from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.monitor.desktop import Panel
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import builtin_tools, install
from bluefish_agent.solver.collaboration import excerpts, tables
from bluefish_agent.solver.routing import select
from bluefish_agent.solver.transport import TransientDecision
from bluefish_agent.task_context import save_input
from bluefish_agent.task_intake import candidates, compact

GOAL = "按区域汇总金额，输出 summary.json 和 report.md。"
TABLES = {
    "a.csv": "区域,金额,内部备注\n北,10.1,地区资料甲\n北,5.2,信息乙\n南,-1.3,信息丙\n",
    "b.csv": "区,实付,标价\n南,6,17\n",
}
DOCS = {"a.txt": "A私有片段\n提交日期为4月8日。", "b.md": "B私有片段\n交付日期为4月9日。"}
PASS = {"verdict": "pass", "reason": ""}
ASK = {"action": "clarify", "question": "请确认退款金额对应的列名", "outputs": [], "metrics": []}


def plan(second="实付", name="summary.json"):
    return {
        "action": "plan",
        "question": "",
        "outputs": [name, "report.md"],
        "metrics": [
            {
                "label": "金额",
                "bindings": [
                    {"source": "s1", "column": "金额", "group_by": "区域"},
                    {"source": "s2", "column": second, "group_by": "区"},
                ],
            }
        ],
    }


def questions():
    return {
        "action": "plan",
        "question": "",
        "outputs": ["quotes.json"],
        "questions": [
            {"source": "s1", "question": "提交日期"},
            {"source": "s2", "question": "交付日期"},
        ],
    }


class Interrupt(BaseException):
    pass


class ScopeTests(unittest.TestCase):
    def test_no_hijack_and_no_external_tools(self):
        files = [{"name": k} for k in TABLES]
        self.assertEqual(select(GOAL, {}, files)[0], "collaboration")
        for text in (
            "【DSH】",
            "【直接执行】",
            "【自研执行】",
            "【容器执行】",
            "筛选",
            "联网",
            "转发",
            "上传到",
            "写代码",
            "去重后",
            "只取前3条",
            "只输出",
            "删除原文件",
            "写入云文档",
            "按月",
        ):
            self.assertNotEqual(select(text + GOAL, {}, files)[0], "collaboration", text)
        self.assertNotEqual(select(GOAL, {}, files, attached=True)[0], "collaboration")
        self.assertNotEqual(select(GOAL, {"origin": "goal"}, files)[0], "collaboration")
        self.assertNotEqual(select(GOAL, {"workflow_kind": "research"}, files)[0], "collaboration")
        self.assertNotEqual(select(GOAL, {"parent_id": "id"}, files)[0], "collaboration")
        self.assertNotEqual(select(GOAL, {}, files[:1])[0], "collaboration")
        self.assertNotEqual(select(GOAL, {}, files + [{"name": "doc.md"}])[0], "collaboration")
        self.assertEqual(
            select(
                "摘录两份附件中交付日期的原文，输出 quotes.json", {}, [{"name": d} for d in DOCS]
            )[0],
            "collaboration",
        )


@unittest.skipUnless(find_spec("jsonschema"), "solver extra")
class Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.work = self.root / "work"
        self.store = JobStore(self.root / "jobs")
        self.core = AssistantCore(self.store, Conversations(self.store, self.work))
        self.desktop = AsyncMock()
        self.core.register("dsh_desktop", self.desktop)
        self.router = install(
            self.core, self.work, {"api_key": "never-reveal-provider-key"}, "test", "unit"
        )
        self.worker = self.router.solver
        self.calls = []
        self.script = []
        self.worker.choose = self.choose
        self.addCleanup(self.desktop.run_job.assert_not_called)

    async def choose(self, packet, schemas):
        self.assertEqual(len(schemas), 1)
        tool = schemas[0]["function"]["name"]
        self.calls.append((tool, packet))
        span = OBSERVER.get()
        span.start("scripted", "unit", len(json.dumps(packet)))
        if not self.script:
            raise AssertionError("unexpected decision")
        answer = self.script.pop(0)
        if isinstance(answer, Exception):
            span.finish("failed", {}, "temporary")
            raise answer
        span.finish("completed", {"total_tokens": 50})
        if callable(answer):
            answer = await answer(packet)
        return tool, answer

    def add(self, goal=GOAL, files=None, key="first", **kwargs):
        source = TABLES if files is None else files
        ids = [
            save_input(self.store, "owner", k, s if isinstance(s, bytes) else s.encode())["id"]
            for k, s in source.items()
        ]
        return self.core.submit("owner", key, goal, input_ids=ids, **kwargs)

    async def run_job(self, job, *actions):
        self.script = list(actions)
        self.assertTrue(await self.core.run_once())
        return self.store.get(job["id"], "owner")

    def state(self, job):
        with self.store.db() as db:
            return json.loads(
                db.execute(
                    "SELECT data FROM collaboration_runs WHERE job=?", (job["id"],)
                ).fetchone()[0]
            )

    def output(self, job, name="summary.json"):
        return self.work / job["id"] / "outputs" / name

    async def test_stats_weighted_mean_scoped_context_and_readback(self):
        job = self.add(acceptance=[{"file": "report.md", "contains": ["金额", "20"]}])
        final = await self.run_job(job, plan(), PASS)
        self.assertEqual(final["state"], "completed", final["error"])
        data = json.loads(self.output(job).read_text("utf8"))["metrics"][0]
        self.assertEqual(
            data["overall"], {"sum": 20, "mean": 5, "min": -1.3, "max": 10.1, "count": 4}
        )
        self.assertEqual({g["group"]: g["sum"] for g in data["groups"]}, {"北": 15.3, "南": 4.7})
        self.assertEqual([t for t, _ in self.calls], ["plan_work", "assess_work"])
        for word in ["地区资料甲", "10.1", "信息丙", "owner", "never-reveal-provider-key"]:
            self.assertNotIn(word, str(self.calls))
        self.assertEqual(len(final["artifacts"]), 2)
        self.assertEqual(self.state(job)["spent"], 100)
        self.assertEqual(self.state(job)["passed"], 3)
        await self.router.run_job(job)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(
            len(
                [
                    n
                    for n in self.store.get(job["id"], "owner")["notifications"]
                    if n["kind"].startswith("file-")
                ]
            ),
            2,
        )

    async def test_replan_bad_field_reuses_good_source(self):
        job = self.add()
        final = await self.run_job(job, plan("不存在"), plan(), PASS)
        self.assertEqual(final["state"], "completed", final["error"])
        self.assertEqual(self.state(job)["reused"], 1)
        self.assertEqual(self.state(job)["executed"], 4)
        self.assertIn("m1_s2", self.calls[1][1]["feedback"][0])
        self.assertNotIn("地区资料甲", str(self.calls[1]))

    async def test_auditor_rejects_plausible_but_wrong_column(self):
        job = self.add()
        final = await self.run_job(
            job, plan("标价"), {"verdict": "revise", "reason": "应使用实付"}, plan(), PASS
        )
        self.assertEqual(final["state"], "completed", final["error"])
        self.assertEqual(self.state(job)["reused"], 1)
        self.assertEqual(self.state(job)["executed"], 5)
        self.assertEqual(
            json.loads(self.output(job).read_text("utf8"))["metrics"][0]["overall"]["sum"], 20
        )
        self.assertEqual(self.calls[2][1]["feedback"], ["应使用实付"])

    async def test_an_actual_miscalculation_is_never_delivered(self):
        original = tables.merge

        def wrong(*args):
            merged = original(*args)
            merged["overall"]["sum"] += 1
            return merged

        with patch.object(tables, "merge", wrong):
            job = self.add()
            final = await self.run_job(job, plan(), plan())
        self.assertEqual(final["state"], "failed")
        self.assertFalse(final["artifacts"])
        self.assertFalse(self.output(job).exists())
        self.assertNotIn("assess_work", [t for t, _ in self.calls])

    async def test_throttling_retries_once_and_counts_attempts(self):
        job = self.add()
        final = await self.run_job(job, TransientDecision("busy"), plan(), PASS)
        self.assertEqual(final["state"], "completed", final["error"])
        state = self.state(job)
        self.assertEqual(state["attempts"], 3)
        self.assertGreater(state["spent"], 4000)

    async def test_exhausted_blocks_decision_and_delivery(self):
        self.worker.file_tokens = 1
        job = self.add()
        final = await self.run_job(job)
        self.assertIn("预算", final["error"])
        self.assertFalse(self.calls)
        self.assertFalse(final["artifacts"])

    async def test_requester_supplies_column_and_inherits_files_and_acceptance(self):
        job = self.add(acceptance=[{"file": "report.md", "contains": ["金额"]}])
        first = await self.run_job(job, ASK)
        self.assertEqual(first["state"], "needs_clarification", first["error"])
        self.assertIn(job["id"], compact(first))
        self.assertTrue(self.state(job)["blocked"])
        self.assertEqual(self.state(job)["runs"], 1)
        with self.store.db() as db:
            project = json.loads(
                db.execute("SELECT data FROM task_context WHERE job=?", (job["id"],)).fetchone()[0]
            )["project_id"]
        self.assertEqual(candidates(self.store, "owner", project)[0]["id"], job["id"])
        self.assertEqual(candidates(self.store, "other", project), [])
        new = self.add(f"续办 {job['id']} 第二张表用实付", {}, "next")
        final = await self.run_job(new, plan(), PASS)
        self.assertEqual(final["state"], "completed", final["error"])
        self.assertIn(GOAL, self.calls[1][1]["goal"])
        self.assertIn("第二张表用实付", self.calls[1][1]["goal"])
        self.assertEqual(self.calls[1][1]["required_files"], ["report.md"])
        self.assertEqual(self.store.get(job["id"], "owner")["state"], "needs_clarification")
        with self.assertRaises(ValueError):
            self.core.submit("other", "key", "补充", parent_id=job["id"])

    async def test_no_inputs_then_material_arrives(self):
        job = self.add("【自主协作】" + GOAL, {})
        first = await self.run_job(job)
        self.assertEqual(first["state"], "needs_clarification")
        self.assertFalse(self.calls)
        new = self.add("材料已补齐", key="more", parent_id=job["id"])
        final = await self.run_job(new, plan(), PASS)
        self.assertEqual(final["state"], "completed", final["error"])

    async def test_no_upgrade_to_dsh_on_conflicts_or_followup(self):
        first = self.add("【DSH】【自主协作】" + GOAL)
        self.assertEqual((await self.run_job(first))["state"], "failed")
        job = self.add(key="q")
        await self.run_job(job, ASK)
        new = self.add("上传到其他地方", {}, "more", parent_id=job["id"])
        final = await self.run_job(new)
        self.assertEqual(final["state"], "failed")
        self.assertEqual(len(self.calls), 1)

    async def test_invalid_output_and_explicit_acceptance_fail_closed(self):
        job = self.add()
        bad = plan("../outside.json")
        final = await self.run_job(job, bad, bad, bad)
        self.assertNotEqual(final["state"], "completed")
        self.assertFalse(final["artifacts"])
        self.assertFalse((self.work / job["id"] / "outside.json").exists())
        job = self.add(
            key="criteria", acceptance=[{"file": "report.md", "contains": ["不存在的内容"]}]
        )
        final = await self.run_job(job, plan(), PASS)
        self.assertEqual(final["state"], "failed")
        self.assertFalse(final["artifacts"])

    async def test_secret_never_reaches_model_or_artifacts(self):
        job = self.add(
            "【自主协作】摘录日期，输出 quotes.json", {**DOCS, "a.txt": "never-reveal-provider-key"}
        )
        final = await self.run_job(job, questions(), {"quotes": ["交付日期为4月9日。"]})
        self.assertIn("凭据", final["error"])
        self.assertNotIn("never-reveal-provider-key", str(self.calls))
        self.assertFalse(final["artifacts"])

    async def test_parallel_extraction_only_sees_assigned_snippets_and_rejects_fabrication(self):
        job = self.add("摘录两份附件的日期原文，输出 quotes.json", DOCS)
        barrier = asyncio.Event()
        started = set()

        async def extract(packet):
            self.assertEqual(set(packet), {"question", "document", "mode"})
            subject = packet["question"]
            started.add(subject)
            if len(started) == 2:
                barrier.set()
            await asyncio.wait_for(barrier.wait(), 2)
            if subject == "提交日期":
                self.assertNotIn("B私有片段", str(packet))
                return {"quotes": ["提交日期为4月8日。"]}
            self.assertNotIn("A私有片段", str(packet))
            return {"quotes": ["编造日期"]}

        final = await self.run_job(
            job,
            questions(),
            extract,
            extract,
            questions(),
            {"quotes": ["交付日期为4月9日。"]},
            PASS,
        )
        self.assertEqual(final["state"], "completed", final["error"])
        self.assertEqual(self.state(job)["reused"], 1)
        self.assertEqual(len(started), 2)
        self.assertNotIn("私有片段", str(self.calls[0]))
        self.assertNotIn("私有片段", str(self.calls[-1]))
        text = self.output(job, "quotes.json").read_text("utf8")
        self.assertNotIn("编造", text)
        self.assertEqual([s["items"][0]["line"] for s in json.loads(text)["sources"]], [2, 2])

    async def test_long_passages_preserve_positions_and_warn(self):
        text = "通用内容。\n" * 4200 + "验收报告交付日期为四月九日。"
        passage = excerpts.passages(text, "验收报告交付日期")
        self.assertLessEqual(sum(map(len, passage)), 3200)
        evidence = excerpts.evidence(text, passage, ["验收报告交付日期为四月九日。"])
        self.assertTrue(evidence["sampled"])
        self.assertEqual(evidence["items"][0]["line"], 4201)

    async def test_xlsx_and_csv_share_statistics_but_formulas_do_not_pass(self):
        from openpyxl import Workbook

        def make(value, extra=False):
            doc = Workbook()
            doc.active.append(["区", "实付", "标价"])
            doc.active.append(["南", value, 17])
            if extra:
                doc.create_sheet("其他")
            raw = io.BytesIO()
            doc.save(raw)
            return {"a.csv": TABLES["a.csv"], "b.xlsx": raw.getvalue()}

        good = await self.run_job(self.add(files=make(6)), plan(), PASS)
        self.assertEqual(good["state"], "completed", good["error"])
        for value, extra in (("=3+3", False), (6, True)):
            bad = await self.run_job(self.add(files=make(value, extra), key=str(value)), plan())
            self.assertFalse(bad["artifacts"])
            self.assertRegex(bad["error"], "工作表|公式")

    async def test_cancel_before_review_never_publishes(self):
        job = self.add()

        async def cancel(_):
            self.store.cancel(job["id"], "owner")
            return PASS

        final = await self.run_job(job, plan(), cancel)
        self.assertEqual(final["state"], "cancelled")
        self.assertFalse(final["artifacts"])
        self.assertFalse(self.output(job).exists())

    async def test_local_renderer_accepts_long_reports_while_model_limit_remains(self):
        from bluefish_agent.solver.registry import Registry

        registry = Registry(builtin_tools())
        with self.assertRaisesRegex(ValueError, "参数过长"):
            registry.validate("write_file", {"name": "report.txt", "content": "r" * 32001})
        with self.assertRaises(ValueError):
            registry.report_writer("report.txt", "r" * 1000001)
        files = {
            "a.csv": "区域,金额\n" + "".join(f"地区{i},{i}\n" for i in range(100)),
            "b.csv": "区,实付\n" + "".join(f"地区{i},{i}\n" for i in range(100)),
        }
        job = self.add(files=files)
        final = await self.run_job(job, plan(), PASS)
        self.assertEqual(final["state"], "completed", final["error"])
        data = self.output(job).read_text("utf-8")
        self.assertGreater(len(data), 32000)
        self.assertEqual(json.loads(data)["metrics"][0]["overall"]["sum"], 9900)

    async def test_wrong_registry_cannot_extend_authority(self):
        for missing in ("read_file", "table_stats", "write_file"):
            self.worker.tools = [t for t in builtin_tools() if t["name"] != missing]
            final = await self.run_job(self.add(key=missing), plan(), PASS)
            self.assertFalse(final["artifacts"])
            self.assertNotEqual(final["state"], "completed")

    async def stop_after(self, job, stage):
        original = Checkpoint.save

        def stop(cp, state, busy=False):
            original(cp, state, busy=busy)
            if state["stage"] == stage and not busy:
                raise Interrupt()

        with patch.object(Checkpoint, "save", stop), self.assertRaises(Interrupt):
            await self.run_job(job, plan(), PASS)
        self.assertEqual(self.store.recover(), 1)
        self.assertEqual(self.store.get(job["id"], "owner")["state"], "queued")

    async def test_recovery_from_review_does_not_run_statistics_or_replan(self):
        job = self.add()
        await self.stop_after(job, "review")
        with patch.object(tables, "statistics", side_effect=AssertionError("replayed")):
            final = await self.run_job(job, PASS)
        self.assertEqual(final["state"], "completed", final["error"])
        self.assertEqual([k for k, _ in self.calls], ["plan_work", "assess_work"])
        self.assertEqual(self.state(job)["attempts"], 2)

    async def test_recovered_verified_job_cannot_overwrite_unexpected_file(self):
        job = self.add()
        await self.stop_after(job, "verified")
        output = self.output(job)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text("foreign content", "utf-8")
        final = await self.run_job(job)
        self.assertEqual(final["state"], "failed")
        self.assertEqual(output.read_text("utf-8"), "foreign content")
        self.assertFalse(final["artifacts"])

    async def test_recheck_digest_on_recovery(self):
        job = self.add()
        await self.stop_after(job, "verified")
        next((self.store.directory / "inputs").rglob("a.csv")).write_text(
            "changed", encoding="utf-8"
        )
        final = await self.run_job(job)
        self.assertEqual(final["state"], "failed")
        self.assertFalse(final["artifacts"])
        self.assertFalse(self.output(job).exists())

    async def test_dashboard_redaction_from_real_journal(self):
        job = self.add()
        await self.run_job(job, plan(), PASS)
        panel = Panel((self.store.directory, {"unit": (self.store.path, "unit", False)}))
        raw = panel.read("unit")
        self.assertTrue(raw["detail"]["nodes"])
        stats = raw["detail"]["collaboration"]
        self.assertEqual(stats["executed"], 3)
        self.assertEqual(stats["rounds"], 1)
        self.assertGreaterEqual(stats["peak"], 1)
        self.assertEqual(raw["detail"]["nodes"][1]["deps"], [0])
        self.assertEqual(
            {n["role"] for n in raw["detail"]["nodes"]},
            {"coordinator", "statistics", "reduce", "auditor"},
        )
        for private in ("地区资料甲", "金额", "10.1", "北", "owner", "a.csv"):
            self.assertNotIn(private, str(raw))
