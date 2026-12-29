"""Associate durable waiting replies; account/chat ownership stays explicit."""

import json
import re
import time
from ...teleagent_inbox import message_time
from .task_store import TaskRepository


class ReplyRecovery:
    def __init__(self, inbox, tools):
        self.inbox, self.tools = inbox, tools
        self.repository = TaskRepository(inbox.db)

    def receive(self, account, sub, messages, coordinator):
        if hasattr(self.tools, "approve_from_owner"):
            self.tools.approve_from_owner(account, sub, messages, coordinator)
        repository = getattr(coordinator, "repository", self.repository)
        waiting = repository.waiting(account)
        for message in messages:
            sender = message.get("sender", {})
            if sender.get("id", sender.get("open_id")) != sub["peer"] or message.get("deleted"):
                continue
            text = message.get("content", "")
            if not isinstance(text, str) or text.startswith("/任务 "):
                continue
            mid = message.get("message_id")
            if not mid:
                continue
            candidates = []
            for plan in waiting:
                data = json.loads(plan["data"])
                wait = data.get("wait", {})
                from_waiter = wait.get("peer") == sub["peer"] and wait.get("chat") == sub["chat"]
                from_requester = (
                    plan["state"] == "waiting_permission"
                    and data["requester"] == sub["peer"]
                    and data["chat"] == sub["chat"]
                )
                if not (from_waiter or from_requester) or message_time(
                    message.get("create_time")
                ) < wait.get("since", time.time()):
                    continue
                candidates.append((plan, data))
            tagged = [x for x in candidates if "[任务:" + x[0]["task"][:8] + "]" in text]
            if "[任务:" in text and not tagged:
                continue
            matches = tagged if tagged else candidates
            if len(matches) != 1:
                continue
            plan, data = matches[0]
            current = repository.get(account, plan["task"])
            if current[0] not in ("waiting", "waiting_permission", "needs_clarification"):
                continue
            # Untagged replies must supply a document link, not arbitrary chatter.
            if not tagged and not re.search(
                r'https://[^\s<>"\']+/(?:docx|wiki)/[A-Za-z0-9_-]+', text
            ):
                continue
            data["steps"].append(
                {
                    "tool": "colleague_reply",
                    "message": mid,
                    "peer": sub["peer"],
                    "from_requester": sub["peer"] == data["requester"],
                    "text": text[:6000],
                }
            )
            data["step"] = 0
            data["delegation_epoch"] = data.get("delegation_epoch", 0) + 1
            data.pop("pending", None)
            links = re.findall(r'https://[^\s<>"\']+/(?:docx|wiki)/[A-Za-z0-9_-]+', text)
            if links and data.get("permission_wait", {}).get("url") not in links:
                data.pop("permission_wait", None)
            with repository.edit(account, plan["task"]) as tx:
                if not tx.can_update(
                    data.get("revision", 0),
                    ("waiting", "waiting_permission", "needs_clarification"),
                ):
                    continue
                inserted = tx.archive_reply(mid)
                if inserted:
                    tx.save_plan(data, "resuming")
                    if data.get("permission_wait"):
                        # One ACL request may unblock several tasks for the same file and
                        # beneficiary. Schedule verification; the text itself grants nothing.
                        pending = data["permission_wait"]
                        for other in waiting:
                            if other["task"] == plan["task"]:
                                continue
                            linked = json.loads(other["data"])
                            permission = linked.get("permission_wait", {})
                            if (
                                linked.get("wait", {}).get("peer") == sub["peer"]
                                and linked.get("wait", {}).get("chat") == sub["chat"]
                                and all(
                                    permission.get(k) == pending.get(k)
                                    for k in ("resource", "purpose", "subject")
                                )
                            ):
                                repository.resume_permission(tx.conn, account, other["task"])
