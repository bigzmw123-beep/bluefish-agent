"""Task command parsing; atomic state mutations belong to TaskRepository."""

import json
import re
import time
from ...feishu_reader import ReadError
from ...agent_core.jobs import TERMINAL_LABELS
from .message_classifier import ACK, CONFIRM_CANDIDATE
from .task_status import STATES
from .task_store import TaskRepository, add_requirement


class TaskCommands:
    def __init__(self, inbox, core, coordinator):
        self.inbox, self.core, self.coordinator = inbox, core, coordinator
        self.repository = getattr(coordinator, "repository", None) or TaskRepository(inbox.db)

    def status_text(self, account, selected):
        state, execution = self.repository.status(account, selected["task_id"])
        if state and state["state"] == "reply_failed":
            return "任务已处理，但结果发送失败，待核对。"
        if execution and hasattr(self.core.store, "get") and selected["state"] == "delegated":
            job = self.core.store.get(execution["job"], execution["scope"])
            if job["state"] == "completed":
                return "执行已完成，正在整理或回传结果。"
            if job["state"] in TERMINAL_LABELS:
                return "执行状态：" + TERMINAL_LABELS[job["state"]] + "。"
        return STATES.get(selected["state"], "状态待确认") + "。"

    def cancel(self, account, task):
        with self.repository.edit(account, task) as tx:
            plan = tx.plan()
            if plan:
                data = json.loads(plan["data"])
                data.pop("wait", None)
                data.pop("pending", None)
                data["cancelled_at"] = time.time()
                if not tx.save_plan(data, "cancelled"):
                    return
            tx.update_task(state="cancelled")
            tx.cancel_materials()
            execution = tx.execution()
        if execution:
            self.core.store.cancel(execution["job"], execution["scope"])

    def followup(self, account, task, mid, text):
        with self.repository.edit(account, task) as tx:
            plan = tx.plan()
            if plan is None:
                if tx.add_requirement(mid, text):
                    tx.append_queued(text)
                return
            if plan["state"] == "cancelled":
                raise ReadError("取消任务不能续办，请明确新建任务")
            if not tx.add_requirement(mid, text):
                return
            data = json.loads(plan["data"])
            add_requirement(data, mid, text)
            data["step"] = 0
            data.pop("pending", None)
            data.pop("wait", None)
            data["resume_after_execution"] = plan["state"] == "delegated"
            state = "delegated" if data["resume_after_execution"] else "resuming"
            tx.save_plan(data, state)
            tx.update_task(state="running", content=data["goal"], claim=data["claim"])

    def reply(self, account, selected, message, peer, chat):
        body = re.sub(r"\[任务:[a-f0-9]{8,32}\]", "", message["content"]).strip()
        confirmed = False
        task = selected["task_id"]
        mid = message["message_id"]
        with self.repository.edit(account, task) as tx:
            row = tx.plan()
            if row is None:
                return
            data = json.loads(row["data"])
            if row["state"] == "needs_clarification" and data.get("execution_question"):
                if (
                    selected["relation"] == "requester"
                    and peer == data["requester"]
                    and chat == data["chat"]
                    and body
                    and not ACK.fullmatch(body)
                    and tx.archive_reply(mid)
                ):
                    from .execution_questions import resume

                    resume(tx, data, mid, body, peer, chat)
                return
            tx.archive_reply(mid)
            replies = data.setdefault("received_replies", [])
            if not any(r["message_id"] == mid for r in replies):
                replies.append({"message_id": mid, "text": body, "received": time.time()})
            if (
                selected["relation"] == "requester"
                and row["state"] == "needs_clarification"
                and data.get("unverified_candidate", {}).get("can_confirm_locator")
                and CONFIRM_CANDIDATE.fullmatch(body)
            ):
                data["confirmed_candidate"] = {"message_id": mid, "text": body, "peer": peer}
                confirmed = True
            if (
                selected["relation"] == "requester"
                and not ACK.fullmatch(body)
                and re.search(r"最新版|改成|加上|必须|只要|不要|负责人|找|联系|产品部|测试部", body)
                and tx.add_requirement(mid, body)
            ):
                add_requirement(data, mid, body)
                tx.update_task(content=data["goal"], claim=data["claim"])
            if confirmed:
                data["delegation_epoch"] = data.get("delegation_epoch", 0) + 1
            tx.save_plan(data, "resuming" if confirmed else None)
        if confirmed or ACK.fullmatch(body):
            return
        if not re.search(
            r"https://\S+/(docx|wiki)/|负责人|找.{2,6}[，,]|负责这个|版本|最新|联系|产品部|测试部|已授权|权限.*(?:开|好了|加)",
            body,
        ):
            return
        self.repository.forget_reply(account, mid)
        routed = {**message, "content": "[任务:" + task[:8] + "] " + body}
        self.coordinator.receive(account, {"peer": peer, "chat": chat}, [routed])
