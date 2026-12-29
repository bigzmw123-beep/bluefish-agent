from dataclasses import replace
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from bluefish_agent.assistant import JobStore
from bluefish_agent.capabilities import REGISTRY, Recovery
from bluefish_agent.contracts import TaskScope, delegation
from bluefish_agent.supervisor.runtime import DelegationRuntime, OwnershipLost
from bluefish_agent.agent_core.model import json_decision, DecisionError
from bluefish_agent.agent_core.model_telemetry import ModelTelemetry
from bluefish_agent.business.feishu.task_store import TaskRepository


class HardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = JobStore(Path(self.tmp.name))
        self.runtime = DelegationRuntime(self.store.db)
        self.scope = TaskScope("feishu", "account", "person", "task")
        self.request = delegation(self.scope, "research", "查资料")
        self.action = {"action": "read_doc", "url": "https://example.invalid/doc"}

    def invoke(self, checkpoint="searching", operation=None):
        return self.runtime.execute(
            self.request, self.action, operation or (lambda: None), lambda: checkpoint
        )

    def test_completed_projection_updates_cached_result_atomically(self):
        self.invoke("waiting_permission")
        self.runtime.sync_parent(self.scope, "completed")
        cached = self.invoke()
        self.assertEqual((cached.status, cached.parent_state), ("completed", "completed"))
        with self.store.db() as db:
            row = db.execute("SELECT state,result FROM specialist_tasks").fetchone()
        self.assertEqual(row[0], json.loads(row[1])["status"])

    def test_cancel_projection_cannot_leave_waiting_success_in_result(self):
        self.invoke("waiting_permission")
        self.runtime.sync_parent(self.scope, "cancelled")
        with self.store.db() as db:
            state, raw = db.execute("SELECT state,result FROM specialist_runs").fetchone()
        self.assertEqual(state, "failed")
        self.assertEqual(json.loads(raw)["parent_state"], "cancelled")

    def test_legacy_cached_result_is_repaired_on_open(self):
        self.invoke("waiting_permission")
        with self.store.db() as db:
            key = db.execute("SELECT id FROM specialist_runs").fetchone()[0]
            db.execute("UPDATE specialist_runs SET state='completed'")
            self.runtime._event(db, key, "parent_event", {"state": "completed"})
        reopened = DelegationRuntime(self.store.db)
        result = reopened.execute(self.request, self.action, Mock(), lambda: "completed")
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.parent_state, "completed")

    def test_unknown_checkpoint_fails_closed(self):
        with self.assertRaises(ValueError):
            self.invoke("new-state-typo")
        self.assertNotEqual(self.runtime.list(self.scope)[0]["state"], "completed")

    def test_request_cannot_grant_executor_access_to_private_search(self):
        forged = replace(self.request, agent="execution", allowed_actions=("read_doc",))
        operation = Mock()
        with self.assertRaises(ValueError):
            self.runtime.execute(forged, self.action, operation, lambda: "completed")
        operation.assert_not_called()

    def test_group_scope_is_checked_independently_of_request_allowlist(self):
        request = replace(self.request, scope=replace(self.scope, principal="group:person"))
        with self.assertRaises(ValueError):
            self.runtime.execute(request, self.action, Mock(), lambda: "completed")

    def test_registry_is_single_source_for_roles_channels_and_recovery(self):
        self.assertEqual(REGISTRY.owner("ask"), "collaboration")
        self.assertNotIn("search_docs", REGISTRY.allowed("research", "feishu", group=True))
        self.assertEqual(REGISTRY.get("computer").recovery_for("qq"), Recovery.REVIEW)
        self.assertEqual(REGISTRY.get("computer").recovery_for("feishu"), Recovery.JOURNALED)

    def test_review_policy_cannot_be_upgraded_by_caller(self):
        request = delegation(replace(self.scope, channel="qq"), "execution", "生成文件")
        with self.assertRaises(ValueError):
            self.runtime.execute(
                request, {"action": "computer"}, Mock(), lambda: "completed", recovery=Recovery.READ
            )
        # A journaled side effect must not be mislabeled as a pure read either.
        request = delegation(self.scope, "execution", "生成文件")
        with self.assertRaises(ValueError):
            self.runtime.execute(
                request, {"action": "computer"}, Mock(), lambda: "completed", recovery=Recovery.READ
            )

    def test_recovery_does_not_steal_live_claim_without_exclusive_lock(self):
        self.runtime._begin(self.request, self.action, True, 0)
        DelegationRuntime(self.store.db).recover()
        self.runtime.assert_owner(next(iter(self.runtime.claims)))

    def test_stale_owner_cannot_finish_or_overwrite_new_owner(self):
        key, _ = self.runtime._begin(self.request, self.action, True, 0)
        newer = DelegationRuntime(self.store.db)
        newer.recover(exclusive=True)
        newer._begin(self.request, self.action, True, 0)
        with self.assertRaises(OwnershipLost):
            self.runtime._finish(key, self.request, self.action, "completed")
        self.runtime._failure(key, RuntimeError(), Recovery.READ)
        newer.assert_owner(key)
        self.assertEqual(newer.list(self.scope)[0]["state"], "running")

    def test_expired_claim_cannot_be_renewed_or_completed(self):
        key, _ = self.runtime._begin(self.request, self.action, True, 0)
        with patch("bluefish_agent.supervisor.runtime.time.time", return_value=time.time() + 1000):
            self.assertFalse(self.runtime.renew(key))
            with self.assertRaises(OwnershipLost):
                self.runtime._finish(key, self.request, self.action, "completed")

    def test_long_operation_renews_lease(self):
        runtime = DelegationRuntime(self.store.db, lease_seconds=1)
        result = runtime.execute(
            self.request, self.action, lambda: time.sleep(1.4), lambda: "completed"
        )
        self.assertEqual(result.status, "completed")

    def repository(self):
        def observer(account, task, data, state, connection=None):
            self.runtime.sync_parent(
                TaskScope("feishu", account, data["requester"], task), state, connection=connection
            )

        return TaskRepository(self.store.db, observer)

    def test_parent_and_child_projection_roll_back_together(self):
        repository = self.repository()
        data = {"requester": "person", "revision": 0, "goal": "查资料"}
        repository.save("account", "task", "waiting_permission", data)
        self.invoke("waiting_permission")
        normal = repository.observer

        def fail(*args, **kwargs):
            normal(*args, **kwargs)
            raise RuntimeError("injected transaction failure")

        repository.observer = fail
        with self.assertRaises(RuntimeError):
            repository.save("account", "task", "completed", data)
        self.assertEqual(repository.get("account", "task")["state"], "waiting_permission")
        self.assertEqual(self.runtime.list(self.scope)[0]["state"], "waiting_external")

    def test_completed_parent_requires_new_revision_to_resume(self):
        repository = self.repository()
        data = {"requester": "person", "revision": 0, "goal": "查资料"}
        repository.save("account", "task", "completed", data)
        self.assertFalse(repository.save("account", "task", "acting", data))
        self.assertTrue(repository.save("account", "task", "resuming", {**data, "revision": 1}))

    def test_older_revision_and_changed_requester_are_rejected(self):
        repository = self.repository()
        data = {"requester": "person", "revision": 2, "goal": "查资料"}
        repository.save("account", "task", "searching", data)
        with repository.edit("account", "task") as tx:
            self.assertFalse(tx.save_plan({**data, "revision": 1}, "acting"))
            self.assertFalse(tx.save_plan({**data, "requester": "other"}, "acting"))


class ModelAccountingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = JobStore(self.tmp.name)
        self.runtime = DelegationRuntime(self.store.db)
        self.metrics = ModelTelemetry(self.store.db, "feishu", "account")
        self.scope = TaskScope("feishu", "account", "person", "task")
        self.request = delegation(self.scope, "research", "查资料")
        self.provider = {
            "base_url": "https://model.invalid/v1",
            "api_key": "not-for-storage",
            "name": "test-provider",
        }

    def call(self, usage=None, content='{"action":"read_doc"}', failure=None):
        reply = {"choices": [{"message": {"content": content}}]}
        if usage is not None:
            reply["usage"] = usage
        opener = Mock()
        if failure:
            opener.open.side_effect = failure
        else:
            from unittest.mock import MagicMock

            response = MagicMock()
            response.__enter__.return_value = io.BytesIO(json.dumps(reply).encode())
            opener.open.return_value = response
        with patch(
            "bluefish_agent.agent_core.model.urllib.request.build_opener", return_value=opener
        ):
            with self.metrics.bind(self.request):
                return json_decision(
                    self.provider,
                    "test-model",
                    "PRIVATE PROMPT",
                    {"secret": "PRIVATE BODY"},
                    {"read_doc"},
                )

    def test_actual_usage_is_recorded_before_any_tool_dispatch_without_double_count(self):
        self.call({"prompt_tokens": 11, "completion_tokens": 5, "total_tokens": 16})
        self.assertEqual(self.runtime.list(self.scope), [])
        self.assertEqual(self.metrics.totals("person", "task")["attempts"], 1)
        self.runtime.execute(
            self.request, {"action": "read_doc"}, lambda: None, lambda: "completed"
        )
        self.assertEqual(self.runtime.tasks(self.scope)[0]["model_calls"], 1)
        self.assertEqual(self.runtime.list(self.scope)[0]["model_calls"], 1)
        self.assertEqual(self.metrics.totals("person", "task")["total_tokens"], 16)

    def test_invalid_output_still_records_billed_usage_and_failure(self):
        with self.assertRaises(DecisionError):
            self.call({"total_tokens": 17}, content="not-json")
        totals = self.metrics.totals("person", "task")
        self.assertEqual((totals["attempts"], totals["failed"], totals["total_tokens"]), (1, 1, 17))

    def test_network_failure_does_not_invent_token_usage(self):
        with self.assertRaises(DecisionError):
            self.call(failure=TimeoutError())
        totals = self.metrics.totals("person", "task")
        self.assertEqual(totals["usage_unknown"], 1)
        self.assertIsNone(totals["total_tokens"])

    def test_cancelled_or_superseded_decision_keeps_cost_record(self):
        self.call({"total_tokens": 9})
        with self.store.db() as db:
            identity = db.execute("SELECT id FROM model_requests").fetchone()[0]
        self.metrics.discard(identity)
        self.assertEqual(self.metrics.totals("person", "task")["total_tokens"], 9)
        self.assertEqual(self.runtime.tasks(self.scope)[0]["state"], "superseded")

    def test_telemetry_never_stores_prompt_body_or_credentials(self):
        self.call()
        with self.store.db() as db:
            rows = db.execute("SELECT * FROM model_requests").fetchall()
        serialized = str([tuple(row) for row in rows])
        for secret in ("PRIVATE PROMPT", "PRIVATE BODY", "not-for-storage"):
            self.assertNotIn(secret, serialized)

    def test_account_and_principal_totals_remain_isolated(self):
        self.call({"total_tokens": 8})
        self.assertEqual(self.metrics.totals("other", "task")["attempts"], 0)
        self.assertEqual(
            ModelTelemetry(self.store.db, "feishu", "other").totals("person", "task")["attempts"], 0
        )


class DecisionCorrectionTests(unittest.TestCase):
    def planner(self, outputs):
        from bluefish_agent.business.feishu.specialist_planner import SpecialistPlanner

        self.model = Mock(side_effect=outputs)
        return SpecialistPlanner(self.model, Mock())

    def data(self):
        return {"requester": "group:chat", "goal": "读取本群文件并统计", "steps": [], "checked": []}

    def test_invalid_model_output_has_one_correction_with_current_capabilities(self):
        from bluefish_agent.agent_core.model import InvalidDecision

        planner = self.planner([InvalidDecision(), {"action": "delegate", "agent": "execution"}])
        self.assertEqual(planner(self.data())["agent"], "execution")
        packet = self.model.call_args.args[1]
        self.assertIn("delegate", packet["allowed_actions"])
        self.assertNotIn("computer", packet["allowed_actions"])
        self.assertNotIn("search_docs", packet["allowed_actions"])
        self.assertIn("decision_feedback", packet)
        self.assertEqual(self.model.call_count, 2)

    def test_invalid_output_correction_is_bounded(self):
        from bluefish_agent.agent_core.model import InvalidDecision
        from bluefish_agent.feishu_reader import ReadError

        planner = self.planner([InvalidDecision(), InvalidDecision()])
        with self.assertRaises(ReadError):
            planner(self.data())
        self.assertEqual(self.model.call_count, 2)

    def test_transport_errors_are_not_retried_as_output_correction(self):
        from bluefish_agent.feishu_reader import ReadError

        planner = self.planner([DecisionError()])
        with self.assertRaises(ReadError):
            planner(self.data())
        self.assertEqual(self.model.call_count, 1)
