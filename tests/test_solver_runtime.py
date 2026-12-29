import asyncio
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import Solver, install, builtin_tools
from bluefish_agent.solver.registry import Registry, ToolContext
from bluefish_agent.solver.routing import select
from bluefish_agent.solver.transport import request_tool
from bluefish_agent.agent_core.model import InvalidDecision
from bluefish_agent.task_context import context, save_input


def write(content="ok", name="out.md"):
    return "write_file", {"name": name, "content": content}


def finish(*names):
    return "finish", {"summary": "已核验", "files": list(names) or ["out.md"]}


class Stub:
    def __init__(self, *steps):
        self.packets = []
        self.steps = iter(steps)

    async def __call__(self, packet, schemas):
        self.packets.append(packet)
        action = next(self.steps)
        if isinstance(action, Exception):
            raise action
        if callable(action):
            action = action()
        return action


class FakeDSH:
    def __init__(self, store):
        self.store = store
        self.ids = []

    async def run_job(self, job):
        self.ids.append(job["id"])
        self.store.finish(job["id"], "completed", "DSH")

    async def stop(self):
        pass


class SelectionTests(unittest.TestCase):
    def test_simple_and_complex(self):
        for goal in (
            "计算 1+2，输出为 total.json",
            "汇总明细，生成 report.docx",
            "筛选订单，输出 paid.csv",
        ):
            self.assertEqual(select(goal, {}, [{"name": "scores.csv"}])[0], "solver")
        for goal in (
            "【DSH】计算1+2，生成 out.md",
            "【并行规划】计算1+2，生成 out.md",
            "调研商品价格并统计销量1，输出 out.md",
            "开发脚本统计 123，生成 out.json",
            "帮我修改仓库并汇总，生成报告",
            "运行测试",
            "总结附件",
        ):
            self.assertEqual(select(goal, {}, [{"name": "input.txt"}])[0], "dsh")
        for spec in ({"parent_id": "abc"}, {"origin": "goal"}, {"workflow_kind": "research"}):
            self.assertEqual(select("统计123，生成 out.md", spec, [])[0], "dsh")
        self.assertEqual(select("统计123，生成 out.md", {}, [], attached=True)[0], "dsh")
        self.assertEqual(select("统计123，生成 out.md", {}, [{"name": "data.xlsm"}])[0], "dsh")

    def test_output_path(self):
        with tempfile.TemporaryDirectory() as root:
            ctx = ToolContext({}, Path(root))
            for name in (
                "..",
                "../n.md",
                r"D:\x.md",
                "temp/x.md",
                "test.md:stream",
                "NUL.txt",
                "COM1.md",
                "CON .md",
                "tmp.py",
                "result.json",
                ".hidden.md",
                "x.txt ",
            ):
                with self.subTest(name=name), self.assertRaises(ValueError):
                    ctx.output(name)
            self.assertEqual(ctx.output("年度报告-1.docx").name, "年度报告-1.docx")

    def test_strict_function_call_envelope(self):
        provider = {"base_url": "https://model.invalid", "api_key": "unused"}
        with patch("urllib.request.build_opener") as opener:
            stream = opener.return_value.open.return_value.__enter__.return_value
            for calls in ([], [{}, {}], [{"function": {"name": "x", "arguments": "oops"}}]):
                stream.read.return_value = json.dumps(
                    {"choices": [{"message": {"tool_calls": calls}}]}
                ).encode()
                with self.assertRaises(InvalidDecision):
                    request_tool(provider, "test", {}, [])
            stream.read.return_value = b'{"choices":[{"message":{"tool_calls":[{"function":{"name":"x","arguments":"{}"}}]}}]}'
            self.assertEqual(request_tool(provider, "test", {}, []), ("x", {}))


@unittest.skipUnless(importlib.util.find_spec("jsonschema"), "install .[solver]")
class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.store = JobStore(self.root / "jobs")
        self.work = self.root / "work"
        self.core = AssistantCore(self.store, Conversations(self.store, self.work))
        self.dsh = FakeDSH(self.store)
        self.core.register("dsh_desktop", self.dsh)
        self.router = install(self.core, self.work, {"api_key": "private-fixture"}, "test", "unit")

    def new(self, goal="生成 out.md", *, data=None, rules=None):
        ids = [] if data is None else [save_input(self.store, "owner", "n.txt", data)["id"]]
        self.store.create("owner", "unique", goal, input_ids=ids, acceptance=rules)
        self.job = self.store.claim()
        return self.job

    def final(self):
        return self.store.get(self.job["id"], "owner")

    async def run_steps(self, *steps, **kwargs):
        choose = Stub(*steps)
        worker = Solver(self.store, self.work, choose, builtin_tools, **kwargs)
        await worker.run_job(self.job)
        return choose.packets

    async def test_integrated_routing_and_duplicate_receipt(self):
        item = save_input(self.store, "owner", "n.txt", b"hello")
        self.router.solver.choose = Stub(("read_file", {"name": "n.txt"}), write("hello"), finish())
        submit = lambda: self.core.submit(
            "owner", "event", "提取通知，生成 out.md", input_ids=[item["id"]], origin="feishu"
        )
        self.job = submit()
        self.assertEqual(context(self.store, self.job["id"])["executor"], "computer")
        await self.core.run_once()
        self.assertEqual(self.final()["state"], "completed")
        self.assertEqual(self.job["id"], submit()["id"])
        self.assertFalse(await self.core.run_once())
        self.assertEqual(self.dsh.ids, [])
        self.assertEqual(len(self.final()["artifacts"]), 1)
        self.assertEqual([n["kind"] for n in self.final()["notifications"]].count("file-0"), 1)
        follow = self.core.submit("owner", "follow", "继续，改成双语", parent_id=self.job["id"])
        await self.core.run_once()
        self.assertEqual(self.dsh.ids, [follow["id"]])

    async def test_repair_wrong_tool_malformed_arguments_and_missing_requirement(self):
        self.new(rules=[{"file": "out.md", "contains": ["approved"]}])
        packets = await self.run_steps(
            ("shell", {}),
            ("write_file", {"name": "out.md", "content": "hi", "cmd": "go"}),
            write(),
            finish(),
            write("approved"),
            finish(),
        )
        self.assertEqual(self.final()["state"], "completed")
        for step in (1, 2, 4):
            self.assertIn("error", packets[step]["observations"][-1])

    async def test_reject_skipped_input_and_undeclared_output(self):
        self.new(data=b"details")
        packets = await self.run_steps(
            write(),
            finish(),
            ("read_file", {"name": "n.txt"}),
            finish("unknown.md"),
            write("details"),
            finish(),
        )
        self.assertIn("附件", packets[1]["observations"][-1]["error"])
        self.assertIn("写好", packets[4]["observations"][-1]["error"])
        self.assertEqual(self.final()["state"], "completed")

    async def test_tampered_input_fails_before_decision(self):
        job = self.new(data=b"source")
        item = context(self.store, job["id"])["input_ids"][0]
        (self.store.directory / "inputs" / item / "n.txt").write_bytes(b"new")
        self.assertEqual(await self.run_steps(write()), [])
        self.assertEqual(self.final()["state"], "failed")

    async def test_file_changed_after_write(self):
        self.new()

        def tamper():
            (self.work / self.job["id"] / "outputs" / "out.md").write_text("tampered", "utf-8")
            return finish()

        await self.run_steps(write(), tamper, steps=2)
        self.assertEqual(self.final()["state"], "failed")
        self.assertEqual(self.final()["artifacts"], [])

    async def test_cancellation_during_model(self):
        self.new()

        def cancel():
            self.store.cancel(self.job["id"], "owner")
            return write()

        await self.run_steps(cancel)
        self.assertEqual(self.final()["state"], "cancelled")
        self.assertFalse((self.work / self.job["id"] / "outputs" / "out.md").exists())

    async def test_no_fallback_or_replay_after_partial_write(self):
        job = self.new("【自研执行】生成 out.md")
        self.router.solver.choose = Stub(write(), RuntimeError("private-fixture"))
        await self.router.run_job(job)
        self.assertEqual(self.final()["state"], "failed")
        self.assertEqual(self.dsh.ids, [])
        self.assertNotIn("private-fixture", str(self.final()))
        self.assertFalse(self.final()["artifacts"])
        self.assertEqual(await self.run_steps(write()), [])

    async def test_interruption_release_no_repeat(self):
        self.new()

        def recover():
            self.store.recover()
            return finish()

        await self.run_steps(write(), recover)
        self.assertEqual(self.final()["state"], "interrupted")
        self.assertFalse(self.final()["artifacts"])
        self.assertEqual(await self.run_steps(write()), [])

    async def test_duplicate_claim_and_timeout(self):
        job = self.new()
        entered = asyncio.Event()

        async def stuck(*args):
            entered.set()
            await asyncio.sleep(60)

        worker = Solver(self.store, self.work, stuck, builtin_tools, timeout=0.3)
        running = asyncio.create_task(worker.run_job(job))
        await asyncio.wait_for(entered.wait(), 2)
        self.assertEqual(await self.run_steps(write()), [])
        await running
        self.assertEqual(self.final()["state"], "interrupted")

    async def test_bad_model_output_stops(self):
        self.new()
        errors = [InvalidDecision("不合法")] * 5
        self.assertEqual(len(await self.run_steps(*errors)), 3)
        self.assertEqual(self.final()["state"], "failed")

    async def test_restricted_python_repairs_failed_assertion(self):
        self.new()

        def attempt(expr):
            return (
                "python_solve",
                {"code": "result = " + expr, "tests": "assert result == 6", "data_json": "[1,2,3]"},
            )

        packets = await self.run_steps(
            attempt("max(data)"), attempt("sum(data)"), write("6"), finish()
        )
        self.assertIn("error", packets[1]["observations"][-1])
        self.assertEqual(packets[2]["observations"][-1]["result"]["tests_passed"], 1)
        self.assertEqual(self.final()["state"], "completed")

    def test_forbid_duplicate_registry(self):
        with self.assertRaises(ValueError):
            Registry(builtin_tools() * 2)

    async def test_paginated_read_does_not_count_one_page_as_entire_input(self):
        self.new(data=b"a" * 4010)
        packets = await self.run_steps(
            ("read_file", {"name": "n.txt"}),
            write(),
            ("read_file", {"name": "n.txt", "offset": 4000}),
            write("complete"),
            finish(),
        )
        self.assertIn("4000", packets[2]["observations"][-1]["error"])
        self.assertEqual(self.final()["state"], "completed")

    async def test_wrong_numeric_field_fails_until_repaired(self):
        data = save_input(self.store, "owner", "table.csv", b"score\n3\n4\n")
        self.store.create("owner", "scores", "统计 score，生成 out.json", input_ids=[data["id"]])
        self.job = self.store.claim()
        packets = await self.run_steps(
            ("table_stats", {"name": "table.csv", "column": "score"}),
            write('{"score_sum":70}', "out.json"),
            finish("out.json"),
            write('{"score_sum":7}', "out.json"),
            finish("out.json"),
        )
        self.assertIn("score_sum", packets[3]["observations"][-1]["error"])
        self.assertEqual(self.final()["state"], "completed")

    async def test_deterministic_projection_and_stable_multikey_sort(self):
        from bluefish_agent.solver.tables import transform_table

        item = save_input(
            self.store, "owner", "source.csv", b"id,price,tag\nB,2,in\nB,110,out\nC,11,in\nA,2,in\n"
        )
        self.store.create(
            "owner",
            "sorted",
            "筛选数据并按价格降序，编号升序排序，生成 sorted.csv",
            input_ids=[item["id"]],
        )
        self.job = self.store.claim()
        args = dict(
            name="source.csv",
            output="sorted.csv",
            columns=["id", "price"],
            where=[dict(column="tag", equals="in")],
            order=[
                dict(column="price", type="number", direction="desc"),
                dict(column="id", type="text", direction="asc"),
            ],
        )
        await self.run_steps(("transform_table", args), finish("sorted.csv"))
        self.assertEqual(self.final()["state"], "completed")
        workspace = self.work / self.job["id"]
        self.assertEqual(
            (workspace / "outputs" / "sorted.csv").read_text("utf-8-sig"),
            "id,price\nC,11\nA,2\nB,2\n",
        )
        ctx = ToolContext(
            {"source.csv": workspace / "inputs" / item["id"] / "source.csv"}, workspace / "outputs"
        )
        with self.assertRaises(ValueError):
            transform_table(ctx, **{**args, "columns": ["missing"]})

    def test_selection_tool_handles_json_and_rejects_unequal_fields(self):
        from bluefish_agent.solver.tables import transform_table

        ctx = ToolContext({"feed.json": self.root / "feed.json"}, self.root)
        source = ctx.inputs["feed.json"]
        source.write_text('[{"a":1,"x":"one"},{"a":2,"x":"two"}]', "utf-8")
        transform_table(ctx, "feed.json", "fields.csv", ["x"])
        self.assertEqual((self.root / "fields.csv").read_text("utf-8-sig"), "x\none\ntwo\n")
        source.write_text('[{"a":1},{"x":"two"}]', "utf-8")
        with self.assertRaises(ValueError):
            transform_table(ctx, "feed.json", "fields.csv", ["a"])
