"""Durable personal-agent decisions. Memory facts are not task states."""

import json
import time
import secrets
from types import SimpleNamespace
from . import business_policy
from ...feishu_reader import ReadError, IdentityUnavailable
from ...contracts import TaskScope, delegation
from ...capabilities import REGISTRY
from ...supervisor.runtime import DelegationRuntime, InvocationBlocked, InvocationBusy
from ...workflows.routing import role_for_action
from . import action_gateway
from .task_store import TaskRepository
from .policy import ACTIONS
from .replies import subject
from .responsibility_discovery import ResponsibilityDiscovery
from .reply_recovery import ReplyRecovery
from .permission_workflow import PermissionWorkflow
from .colleague_inquiry import ColleagueInquiry
from .document_delivery import DocumentDelivery
from .settings import DEFAULT_LIMITS


class FeishuSupervisor:
    def __init__(self, inbox, tools, decide, delegate, limits=DEFAULT_LIMITS):
        self.inbox, self.tools, self.decide, self.delegate = inbox, tools, decide, delegate
        self.limits = limits
        self.execution_materials = None
        self.specialists = DelegationRuntime(inbox.db)
        self.repository = TaskRepository(inbox.db, self.observe_task_state)
        self.states = self.repository
        self.responsibility = ResponsibilityDiscovery(tools, limits)
        self.document_delivery = DocumentDelivery(
            inbox,
            tools,
            self.save,
            self.clarify,
            self.defer_responsibility,
            self.delivery_permissions,
            self.delegate_after_materials,
        )
        self.reply_recovery = ReplyRecovery(inbox, tools)
        self.permission_workflow = PermissionWorkflow(inbox, tools, self.save, self.report_blocked)
        self.colleague_inquiry = ColleagueInquiry(
            inbox, tools, self.save, self.clarify, self.defer_responsibility
        )
        self.repository.repair_deliveries()

    def save(self, account, task, state, data):
        data["advanced_at"] = time.time()
        if state != "needs_attention" and data.get("error"):
            data.setdefault("error_history", []).append(data.pop("error"))
        return self.repository.save(account, task, state, data)

    def observe_task_state(self, account, task, data, state, connection=None):
        self.specialists.sync_parent(
            TaskScope("feishu", account, data["requester"], task), state, connection=connection
        )

    def accept(self, account, task):
        if self.inbox.reader.cli.account()[0] != account:
            raise ReadError("账号已变化")
        token = secrets.token_urlsafe(24)
        data = {
            "goal": task["content"],
            "requester": task["peer"],
            "chat": task["chat"],
            "claim": token,
            "original_goal": task["content"],
            "requirements": [],
            "revision": 0,
            "steps": [],
            "sources": [],
            "checked": [],
            "step": 0,
            "created": time.time(),
        }
        from .work_schedule import schedule

        data["reminders_enabled"] = True
        data.update(schedule(data["goal"], data["created"]))
        try:
            self.repository.claim(account, task["task_id"], token, data)
        except ValueError as error:
            raise ReadError("任务已被领取") from error
        if hasattr(self.tools, "materials"):
            data["material_request"] = self.tools.materials.request(
                account, task["task_id"], {"description": data["goal"]}
            )
            files = self.repository.inputs(account, task["task_id"])
            data["prepared_input_ids"] = list(dict.fromkeys(r[0] for r in files))
            for row in files:
                info = json.loads(row[1])
                data["steps"].append(
                    {
                        "tool": "read_doc" if info["content"] else "attachment_received",
                        "argument": info["url"],
                        "result": info,
                    }
                )
                if info["content"]:
                    data["checked"].append(info["url"])
            self.save(account, task["task_id"], "searching", data)

    def receive(self, account, sub, messages):
        return self.reply_recovery.receive(account, sub, messages, self)

    def advance(self):
        self.current = None
        account, _ = self.inbox.reader.cli.account()
        row = self.repository.next(account)
        if row is None:
            return False
        task = row["task"]
        data = json.loads(row["data"])
        data["task_id"] = task
        data["account"] = account
        if row["state"] == "resuming":
            self.observe_task_state(account, task, data, "resuming")
        self.current = (account, task, data)
        context = self.business_context()
        if business_policy.prepare(context, account, task, data):
            return True
        action = business_policy.choose(context, account, task, data)
        if action is None:
            return True
        current = self.repository.get(account, task)
        if (
            current is None
            or current["state"] == "cancelled"
            or json.loads(current["data"]).get("revision", 0) != data.get("revision", 0)
        ):
            if (
                data.get("new_model_decision")
                and data.get("model_request_id")
                and getattr(self.decide, "metrics", None)
            ):
                self.decide.metrics.discard(
                    data["model_request_id"],
                    "cancelled" if current and current["state"] == "cancelled" else "superseded",
                )
            self.current = None
            return False
        if not isinstance(action, dict) or action.get("action") not in ACTIONS | {"delegate"}:
            raise ReadError("协调层决策格式无效")
        if action["action"] == "delegate":
            return self.handoff(account, task, data, action)
        own_searched = any(
            s.get("tool") in ("search_local", "search_docs", "search_messages")
            for s in data["steps"]
        )
        if action["action"] == "search_cards" and not own_searched:
            action = {"action": "search_local", "query": subject(data["goal"])}
        data["pending"] = action
        if not self.save(account, task, "acting", data):
            return False
        kind = action["action"]
        if kind not in REGISTRY.allowed(
            role_for_action(kind), "feishu", group=data["requester"].startswith("group:")
        ):
            self.clarify(
                account,
                task,
                data,
                "群任务目前仅使用本群公告、消息附件和独立电脑任务，不读取私人资料。",
            )
            return True
        return self.run_specialist_action(account, task, data, action)

    def handoff(self, account, task, data, action):
        source, target = data["active_specialist"], action.get("agent")
        if target not in REGISTRY.roles():
            raise ReadError("未知子智能体")
        if not REGISTRY.agent_enabled(target, "feishu", data["requester"].startswith("group:")):
            raise ReadError("群任务不允许查询私人联系人")
        request = self.new_request(account, task, data, source)

        def transfer():
            history = data.setdefault("handoffs", [])
            if (
                sum(h.get("revision") == data.get("revision", 0) for h in history) >= 4
                or target == source
            ):
                self.clarify(account, task, data, "任务缺口仍不明确，请补充目标或所需资料。")
                return
            history.append(
                {
                    "from": source,
                    "to": target,
                    "reason": str(action.get("reason", ""))[:300],
                    "revision": data.get("revision", 0),
                }
            )
            data["active_specialist"] = target
            data["step"] += 1
            data.pop("pending", None)
            if target == "collaboration" and self.defer_responsibility(
                account, task, data, "specialist_material_gap"
            ):
                return
            self.save(account, task, "searching", data)

        self.specialists.execute(
            request,
            action,
            transfer,
            lambda: self.parent_state(account, task),
            recovery=REGISTRY.get(action["action"]).recovery,
            model_calls=self.decision_count(data),
        )
        return True

    def decision_count(self, data):
        count = int(data.pop("new_model_decision", False))
        return 0 if getattr(self.decide, "metrics", None) else count

    def new_request(self, account, task, data, role, *, goal=None, refs=None):
        return delegation(
            TaskScope("feishu", account, data["requester"], task),
            role,
            goal or data["goal"],
            revision=data.get("revision", 0),
            step=data["step"],
            epoch=data.get("delegation_epoch", 0),
            group=data["requester"].startswith("group:"),
            material_refs=refs or (),
        )

    def parent_state(self, account, task):
        return self.repository.get(account, task)[0]

    def delegate_after_materials(self, account, task, data):
        request = self.new_request(
            account, task, data, "execution", refs=data.get("prepared_input_ids", [])
        )

        def dispatch():
            self.delegate(account, task, data)
            self.save(account, task, "delegated", data)

        self.specialists.execute(
            request,
            {"action": "computer"},
            dispatch,
            lambda: self.parent_state(account, task),
            recovery=REGISTRY.get("computer").recovery,
        )

    def run_specialist_action(self, account, task, data, action):
        role = role_for_action(action["action"], data.get("active_specialist"))
        request = self.new_request(
            account,
            task,
            data,
            role,
            goal=data.get("material_need", {}).get("description"),
            refs=data.get("prepared_input_ids", []) + data.get("checked", []),
        )

        checkpoint = lambda: self.parent_state(account, task)

        self.specialists.execute(
            request,
            action,
            lambda: action_gateway.execute(self, account, task, data, action),
            checkpoint,
            recovery=REGISTRY.get(action["action"]).recovery,
            model_calls=self.decision_count(data),
        )
        return True

    def defer_responsibility(self, account, task, data, reason):
        if not self.responsibility.start(data, reason):
            return False
        data.pop("pending", None)
        return self.save(account, task, "searching", data)

    def responsibility_question(self, data):
        return business_policy.question(self.business_context(), data)

    def business_context(self):
        names = (
            "tools",
            "inbox",
            "limits",
            "responsibility",
            "report_blocked",
            "delivery_permissions",
            "save",
            "defer_responsibility",
            "clarify",
            "responsibility_question",
            "decide",
        )
        return SimpleNamespace(**{name: getattr(self, name) for name in names})

    def verified_documents(self, data, urls, verification=()):
        return self.document_delivery.verified_documents(data, urls, verification)

    def delivery_permissions(self, account, task, data, urls, action):
        return self.permission_workflow.delivery_permissions(account, task, data, urls, action)

    def wait_permission(self, account, task, data, url, purpose, action, outcome):
        return self.permission_workflow.wait_permission(
            account, task, data, url, purpose, action, outcome
        )

    def clarify(self, account, task, data, question):
        data["wait"] = {"peer": data["requester"], "chat": data["chat"], "since": time.time()}
        self.inbox.sender.send(
            data["requester"],
            question + "\n[任务:" + task[:8] + "]",
            "clarify-" + task + "-r" + str(data.get("revision", 0)) + "-" + str(data["step"]),
        )
        data.pop("pending", None)
        data["step"] += 1
        self.save(account, task, "needs_clarification", data)

    def block_current(self, error):
        if getattr(self, "current", None):
            account, task, data = self.current
            if isinstance(error, (IdentityUnavailable, InvocationBusy)):
                data["identity_wait"] = True
                self.save(account, task, "resuming", data)
                self.current = None
                return
            if isinstance(error, InvocationBlocked):
                data["manual_review"] = True
            data["error"] = str(error)
            self.report_blocked(
                account,
                task,
                data,
                "处理时遇到问题，进度已保存，暂时需要核对。你可以查询任务进度。",
            )
            self.current = None

    def report_blocked(self, account, task, data, message):
        if not self.save(account, task, "needs_attention", data):
            return
        import hashlib

        digest = hashlib.sha256(str(data.get("error", "")).encode()).hexdigest()[:8]
        key = "blocked-" + task + "-" + digest
        try:
            self.inbox.sender.send(data["requester"], message + "\n[任务:" + task[:8] + "]", key)
        except Exception as exc:
            data["notification_error"] = type(exc).__name__
            data["manual_review"] = True
            self.save(account, task, "needs_attention", data)

    def resume_attention(self):
        account, _ = self.inbox.reader.cli.account()
        self.repository.resume_attention(account)
