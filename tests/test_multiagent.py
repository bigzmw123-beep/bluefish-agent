from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
import json
import tempfile
import time
import unittest
from unittest.mock import Mock

from bluefish_agent.assistant import JobStore
from bluefish_agent.contracts import TaskScope, AgentRequest
from bluefish_agent.supervisor.runtime import DelegationRuntime, InvocationBusy, InvocationBlocked
from bluefish_agent.business.feishu.specialist_planner import SpecialistPlanner
from bluefish_agent.feishu_reader import IdentityUnavailable, ReadError
import test_feishu_collaboration_workflow as fixtures


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = JobStore(Path(self.tmp.name))
        self.runtime = DelegationRuntime(self.store.db)
        self.scope = TaskScope("feishu", "account", "owner", "task")
        self.request = AgentRequest(self.scope, "research", "寻找说明文档", 0, 0, ("read_doc",))
        self.action = {"action": "read_doc", "url": "https://example.invalid/doc"}

    def run_step(self, request=None, operation=None, state="searching", **kwargs):
        return self.runtime.execute(
            request or self.request,
            self.action,
            operation or (lambda: None),
            lambda: state,
            **kwargs,
        )

    def test_completed_invocation_is_not_executed_again(self):
        operation = Mock()
        self.run_step(operation=operation, model_calls=1)
        DelegationRuntime(self.store.db).execute(
            self.request, self.action, operation, lambda: "searching"
        )
        operation.assert_called_once()
        self.assertEqual(self.runtime.list(self.scope)[0]["model_calls"], 1)
        self.assertEqual(self.runtime.tasks(self.scope)[0]["state"], "active")
        self.run_step(request=replace(self.request, step=1), state="completed", model_calls=1)
        tasks = self.runtime.tasks(self.scope)
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["model_calls"], 2)
        self.assertEqual(tasks[0]["state"], "completed")

    def test_account_channel_and_principal_are_all_isolated(self):
        self.run_step()
        for scope in (
            replace(self.scope, channel="qq"),
            replace(self.scope, account="other"),
            replace(self.scope, principal="other"),
        ):
            self.assertEqual(self.runtime.list(scope), [])
            if scope.channel == "qq":
                request = replace(
                    self.request, scope=scope, agent="execution", allowed_actions=("computer",)
                )
                self.runtime.execute(
                    request, {"action": "computer"}, lambda: None, lambda: "completed"
                )
            else:
                self.run_step(request=replace(self.request, scope=scope))
        self.assertEqual(len(self.runtime.list(self.scope)), 1)

    def test_capability_check_precedes_operation(self):
        operation = Mock()
        with self.assertRaises(ValueError):
            self.run_step(
                request=replace(self.request, allowed_actions=("search_docs",)), operation=operation
            )
        operation.assert_not_called()

    def test_same_permission_read_runs_again_after_new_reply_epoch(self):
        operation = Mock()
        self.run_step(operation=operation, state="waiting_permission")
        self.runtime.sync_parent(self.scope, "resuming")
        self.run_step(request=replace(self.request, epoch=1), operation=operation)
        self.assertEqual(operation.call_count, 2)

    def test_identity_wait_is_retryable_and_keeps_same_request(self):
        operation = Mock(side_effect=IdentityUnavailable("not verified"))
        with self.assertRaises(IdentityUnavailable):
            self.run_step(operation=operation)
        operation.side_effect = None
        self.run_step(operation=operation)
        self.assertEqual(operation.call_count, 2)

    def test_concurrent_runtime_cannot_take_running_operation(self):
        self.runtime._begin(self.request, self.action, False, 0)
        operation = Mock()
        with self.assertRaises(InvocationBusy):
            DelegationRuntime(self.store.db).execute(
                self.request, self.action, operation, lambda: "searching"
            )
        operation.assert_not_called()

    def test_unjournaled_interrupted_side_effect_requires_review(self):
        self.runtime._begin(self.request, self.action, False, 0)
        recovered = DelegationRuntime(self.store.db)
        recovered.recover(exclusive=True)
        operation = Mock()
        with self.assertRaises(InvocationBlocked):
            recovered.execute(self.request, self.action, operation, lambda: "searching")
        operation.assert_not_called()

    def test_journal_guarded_operation_can_resume_without_second_network_write(self):
        network = Mock()
        receipts = {}

        def journaled():
            if "stable" not in receipts:
                network()
                receipts["stable"] = "sent"

        self.runtime._begin(self.request, self.action, True, 0)
        journaled()  # crash after external receipt but before subtask checkpoint
        recovered = DelegationRuntime(self.store.db)
        recovered.recover(exclusive=True)
        recovered.execute(
            self.request, self.action, journaled, lambda: "completed", replay_safe=True
        )
        network.assert_called_once()

    def test_waiting_subtask_resolves_on_parent_event(self):
        self.run_step(state="delegated")
        self.assertEqual(self.runtime.list(self.scope)[0]["state"], "waiting_external")
        self.runtime.sync_parent(self.scope, "completed")
        self.assertEqual(self.runtime.list(self.scope)[0]["state"], "completed")

    def test_budget_and_scope_are_required(self):
        with self.assertRaises(ValueError):
            replace(self.request, step=13)
        with self.assertRaises(ValueError):
            TaskScope("feishu", "", "owner", "task")


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.next_action = {"action": "computer"}

        def model(prompt, packet, actions):
            self.calls.append((prompt, packet, actions))
            return self.next_action

        self.planner = SpecialistPlanner(
            model, SimpleNamespace(policy=lambda: {"responsibilities": {"private-owner": "secret"}})
        )
        self.data = {
            "requester": "ou_owner",
            "goal": "生成一个Word文件",
            "steps": [],
            "checked": [],
        }

    def test_execution_uses_own_prompt_without_private_body_or_responsibilities(self):
        self.data["steps"] = [
            {"tool": "read_doc", "argument": "doc-ref", "result": {"content": "PRIVATE-BODY"}}
        ]
        self.planner(self.data)
        prompt, packet, actions = self.calls[0]
        self.assertIn("执行协调智能体", prompt)
        self.assertNotIn("PRIVATE-BODY", json.dumps(packet))
        self.assertEqual(packet["responsibility_facts"], {})
        self.assertNotIn("ask", actions)

    def test_material_gap_selects_research_instead_of_recursing_executor(self):
        self.data["material_need"] = {"description": "接口说明", "must_include": ["鉴权"]}
        self.next_action = {"action": "search_local", "query": "接口说明"}
        self.planner(self.data)
        self.assertIn("资料智能体", self.calls[0][0])
        self.assertTrue(self.calls[0][1]["material_subtask"])

    def test_group_cannot_receive_private_search_capability(self):
        self.data["requester"] = "group:actor"
        self.next_action = {"action": "search_docs", "query": "私人文档"}
        with self.assertRaises(ReadError):
            self.planner(self.data)
        self.assertNotIn("search_docs", self.calls[0][2])

    def test_collaboration_cannot_call_executor_or_other_agent_directly(self):
        self.data.update(active_specialist="collaboration", specialist_revision=0)
        self.next_action = {"action": "computer"}
        with self.assertRaises(ReadError):
            self.planner(self.data)


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.WorkflowTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.case.tools.policy = lambda: {}

    def test_research_to_colleague_wait_reply_and_delivery_uses_same_parent(self):
        c = self.case
        actions = iter(
            [
                {"action": "search_local", "query": "云小栈"},
                {"action": "delegate", "agent": "collaboration", "reason": "需要负责人提供文档"},
                {"action": "ask", "name": "同事", "question": "提供文档"},
                {"action": "read_doc", "url": fixtures.URL},
                c.finish_action(),
            ]
        )
        prompts = []

        def model(prompt, packet, allowed):
            prompts.append(prompt)
            return next(actions)

        c.c.decide = SpecialistPlanner(model, c.tools)
        task = c.task()
        for _ in range(3):
            c.c.advance()
        self.assertEqual(c.plan(task)[0], "waiting")
        waiting = c.plan(task)[1]["wait"]
        c.c.receive(
            "acct",
            {"peer": "ou_provider", "chat": waiting["chat"]},
            [
                {
                    "message_id": "om_material",
                    "sender": {"id": "ou_provider"},
                    "create_time": time.time() + 1,
                    "content": "[任务:" + task[:8] + "] " + fixtures.URL,
                }
            ],
        )
        for _ in range(2):
            c.c.advance()
        self.assertEqual(c.plan(task)[0], "completed")
        scope = TaskScope("feishu", "acct", "ou_owner", task)
        records = c.c.specialists.list(scope)
        self.assertEqual({r["agent"] for r in records}, {"research", "collaboration"})
        self.assertEqual(sum(r["model_calls"] for r in records), len(prompts))
        self.assertIn("协作智能体", prompts[2])

    def test_execution_delegation_is_a_durable_subtask_with_no_extra_router_model(self):
        c = self.case
        c.c.decide = SpecialistPlanner(lambda *args: {"action": "computer"}, c.tools)
        task = c.task("生成一份三天学习计划")
        c.c.advance()
        self.assertEqual(c.plan(task)[0], "delegated")
        records = c.c.specialists.list(TaskScope("feishu", "acct", "ou_owner", task))
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["agent"], "execution")
        self.assertEqual(records[0]["model_calls"], 1)
