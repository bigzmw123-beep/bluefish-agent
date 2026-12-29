"""Validated message routing with durable inbox, no model side-effect authority."""

from contextlib import nullcontext
import hashlib
import json
import re
import time
import uuid
from ...agent_core.conversation_context import ConversationContext
from ...teleagent_inbox import message_time
from .message_classifier import ACK
from .task_commands import TaskCommands


class TaskRouter:
    def __init__(
        self, inbox, coordinator, core, classifier, chat_response=None, *, work_only=False
    ):
        self.inbox, self.coordinator, self.core, self.classifier = (
            inbox,
            coordinator,
            core,
            classifier,
        )
        self.commands = TaskCommands(inbox, core, coordinator)
        self.context = ConversationContext(inbox.db)
        self.chat_response = chat_response
        self.work_only = work_only
        with inbox.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS routing_activation(account TEXT PRIMARY KEY,since REAL);
                CREATE TABLE IF NOT EXISTS routed_messages(account TEXT,message TEXT,chat TEXT,peer TEXT,payload TEXT,state TEXT,decision TEXT,result TEXT,PRIMARY KEY(account,message));
                CREATE TABLE IF NOT EXISTS task_requirements(account TEXT,task TEXT,message TEXT,text TEXT,PRIMARY KEY(account,task,message));
            """)
            account, _ = inbox.reader.cli.account()
            db.execute(
                "INSERT OR IGNORE INTO routing_activation VALUES(?,?)", (account, time.time())
            )
            db.execute(
                "UPDATE routed_messages SET state='needs_attention',result='路由进程中断，待核对' WHERE state='routing'"
            )

    def capture(self, account, sub, messages):
        with self.inbox.db() as db:
            db.execute(
                "INSERT OR IGNORE INTO routing_activation VALUES(?,?)", (account, time.time())
            )
            since = db.execute(
                "SELECT since FROM routing_activation WHERE account=?", (account,)
            ).fetchone()[0]
        count = 0
        for message in sorted(messages, key=lambda m: message_time(m.get("create_time"))):
            mid = message.get("message_id")
            if not mid:
                continue
            with self.inbox.db() as db:
                if db.execute(
                    "SELECT 1 FROM routed_messages WHERE account=? AND message=?", (account, mid)
                ).fetchone():
                    continue
            sender = message.get("sender", {})
            if (
                sender.get("id", sender.get("open_id")) != sub["peer"]
                or message.get("deleted")
                or message.get("msg_type") not in ("text", "file")
            ):
                continue
            if message_time(message.get("create_time")) < max(since, sub["since"]):
                continue
            mid = message.get("message_id")
            text = message.get("content", "")
            try:
                decoded = json.loads(text)
                if isinstance(decoded, dict):
                    text = decoded.get("text", "")
            except (ValueError, TypeError):
                pass
            if message.get("msg_type") == "file":
                try:
                    file = json.loads(message.get("content", ""))
                except (ValueError, TypeError):
                    continue
                if (
                    not isinstance(file, dict)
                    or not file.get("file_key")
                    or not isinstance(file.get("file_name"), str)
                ):
                    continue
                text = "补充附件：" + file["file_name"]
                message = {**message, "file": file}
            if not mid or not isinstance(text, str) or not text.strip() or len(text) > 6000:
                continue
            if hasattr(self.inbox.sender, "is_outbound") and self.inbox.sender.is_outbound(
                account, sub["peer"], text, mid
            ):
                continue
            message = {**message, "content": text}
            with self.inbox.db() as db:
                count += db.execute(
                    "INSERT OR IGNORE INTO routed_messages VALUES(?,?,?,?,?,?,?,?)",
                    (
                        account,
                        mid,
                        sub["chat"],
                        sub["peer"],
                        json.dumps(message, ensure_ascii=False),
                        "queued",
                        "{}",
                        "",
                    ),
                ).rowcount
        return count

    def candidates(self, account, chat, peer, limit=True):
        rows = []
        with self.inbox.db() as db:
            for task in db.execute(
                "SELECT t.*,p.state AS plan_state,p.data AS plan_data FROM tasks t LEFT JOIN agent_plans p ON p.account=t.account AND p.task=t.task_id WHERE t.account=? ORDER BY t.rowid DESC",
                (account,),
            ):
                data = json.loads(task["plan_data"]) if task["plan_data"] else {}
                wait = data.get("wait", {})
                relation = (
                    "requester"
                    if task["peer"] == peer and task["chat"] == chat
                    else "waiting_contact"
                    if wait.get("peer") == peer and wait.get("chat") == chat
                    else None
                )
                if relation:
                    rows.append(
                        {
                            "task_id": task["task_id"],
                            "goal": data.get("goal", task["content"])[:250],
                            "state": task["plan_state"] or task["state"],
                            "relation": relation,
                        }
                    )
        return self.shortlist(rows) if limit else rows

    @staticmethod
    def shortlist(rows):
        active = [r for r in rows if r["state"] not in ("completed", "cancelled", "failed")]
        terminal = [r for r in rows if r["state"] in ("completed", "cancelled", "failed")]
        return active[:15] + terminal[:5]

    def reference(self, account, message, candidates):
        parent = message.get("parent_id") or message.get("reply_to_message_id")
        reply = message.get("reply_to")
        if not parent and isinstance(reply, dict):
            parent = reply.get("message_id")
        if parent:
            with self.inbox.db() as db:
                task = db.execute(
                    "SELECT task_id FROM tasks WHERE account=? AND message_id=?", (account, parent)
                ).fetchone()
                if task:
                    return task[0], False
                for row in db.execute(
                    "SELECT task,data FROM agent_plans WHERE account=?", (account,)
                ):
                    if json.loads(row["data"]).get("wait", {}).get("message_id") == parent:
                        return row["task"], False
            if hasattr(self.inbox.sender, "task_for_receipt"):
                task = self.inbox.sender.task_for_receipt(account, parent)
                if task:
                    return task, False
            return None, True
        tag = re.search(r"\[任务:([a-f0-9]{8,32})\]", message.get("content", ""))
        if tag:
            ids = [t["task_id"] for t in candidates if t["task_id"].startswith(tag[1])]
            return (ids[0], False) if len(ids) == 1 else (None, True)
        return None, False

    def process_once(self):
        account, _ = self.inbox.reader.cli.account()
        with self.inbox.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM routed_messages WHERE account=? AND state='queued' ORDER BY rowid LIMIT 1",
                (account,),
            ).fetchone()
            if row is None:
                return False
            db.execute(
                "UPDATE routed_messages SET state='routing' WHERE account=? AND message=?",
                (account, row["message"]),
            )
        message = json.loads(row["payload"])
        text = message["content"]
        peer = row["peer"]
        chat = row["chat"]
        mid = row["message"]
        try:
            if self.work_only and re.match(r"^/纠正(?:\s|$)", text):
                from .feedback import record

                response = record(self.inbox, account, chat, peer, message)
                self.done(account, mid, "feedback", response)
                self.inbox.sender.send(
                    peer,
                    response,
                    "feedback-" + hashlib.sha256((account + mid).encode()).hexdigest()[:32],
                )
                return True
            if re.fullmatch(r"允许分享\s*\[任务:[a-f0-9]{8}\]", text.strip()):
                self.coordinator.receive(account, {"peer": peer, "chat": chat}, [message])
                self.done(account, mid, "reply", "")
                return True
            all_candidates = self.candidates(account, chat, peer, limit=False)
            candidates = self.shortlist(all_candidates)
            explicit, unresolved = self.reference(account, message, all_candidates)
            if explicit and explicit not in {t["task_id"] for t in candidates}:
                candidates = [t for t in all_candidates if t["task_id"] == explicit] + candidates[
                    :19
                ]
            context = self.context.snapshot(account, chat, peer)
            if message.get("file"):
                active = [
                    t for t in candidates if t["state"] not in ("completed", "cancelled", "failed")
                ]
                target = explicit or (
                    active[0]["task_id"] if len(active) == 1 and not unresolved else ""
                )
                decision = {"action": "reply" if target else "clarify", "task_id": target}
            else:
                if self.work_only:
                    from .feedback import examples

                    context["examples"] = examples(self.inbox, account, chat, peer)
                with self.model_span(account, peer, mid, "message_router"):
                    decision = self.classifier.classify(
                        text, candidates, context, explicit, unresolved
                    )
            task_id = decision.get("task_id", "")
            action = decision["action"]
            selected = next((t for t in candidates if t["task_id"] == task_id), None)
            if action in ("reply", "followup", "status", "cancel"):
                if selected is None or selected["relation"] != "requester" and action != "reply":
                    action = "clarify"
                if (
                    selected
                    and selected["state"] == "cancelled"
                    and action in ("reply", "followup")
                ):
                    action = "clarify"
            self.context.append(
                account, chat, peer, mid, "user", text, message_time(message.get("create_time"))
            )
            response = ""
            response_key = "msg-" + hashlib.sha256((account + mid).encode()).hexdigest()[:32]
            if action == "new_task":
                goal = re.sub(r"^/(?:电脑任务|任务)\s+", "", text).strip()
                with self.inbox.db() as db:
                    db.execute(
                        "INSERT OR IGNORE INTO tasks VALUES(?,?,?,?,?,?,?,?,?)",
                        (account, uuid.uuid4().hex, peer, chat, mid, goal, "queued", "", ""),
                    )
                    created = db.execute(
                        "SELECT task_id FROM tasks WHERE account=? AND message_id=?", (account, mid)
                    ).fetchone()[0]
                response = "收到，开始处理，有结果就回你。"
                response_key = "ack-" + created
            elif action == "chat" and self.work_only:
                pass
            elif action in ("chat", "work_question"):
                if not ACK.fullmatch(text.strip()):
                    with self.model_span(account, peer, mid, "conversation"):
                        response = (
                            self.chat_response(text, {} if self.work_only else context)
                            if self.chat_response
                            else "在的，直接说需要我帮什么就好。"
                        )
                        if not isinstance(response, str) or not response.strip():
                            response = "在的，直接说需要我帮什么就好。"
                        response = response.strip()[:120]
            elif action == "status":
                response = self.status_text(account, selected)
            elif action == "cancel":
                if selected["state"] == "completed":
                    response = "这项已经完成，已产生的结果不能靠取消撤回。"
                else:
                    self.cancel(account, task_id)
                    response = "已取消，不再继续处理。"
            elif action == "reply":
                if message.get("file"):
                    from .attachments import TaskAttachments

                    TaskAttachments(self.inbox, self.core).attach(
                        account, task_id, message, peer, chat
                    )
                    response = "附件已关联原任务。"
                else:
                    self.reply(account, selected, message, peer, chat)
            elif action == "followup":
                self.followup(account, task_id, mid, text)
                response = "已记下，按这个要求继续。"
            else:
                response = "你指哪项任务？说下任务内容就好。"
            self.done(account, mid, action, response)
            if response:
                key = response_key
                receipt = self.inbox.sender.send(peer, response, key)
                self.context.append(
                    account,
                    chat,
                    peer,
                    receipt.get("message_id", key),
                    "assistant",
                    response,
                    time.time(),
                )
            return True
        except Exception as exc:
            with self.inbox.db() as db:
                db.execute(
                    "UPDATE routed_messages SET state='needs_attention',result=? WHERE account=? AND message=?",
                    (type(exc).__name__, account, mid),
                )
            raise

    def model_span(self, account, peer, parent, role):
        metrics = getattr(self, "metrics", None)
        return (
            metrics.bind(principal=peer, parent=parent, agent=role, account=account)
            if metrics
            else nullcontext()
        )

    def done(self, account, mid, action, response):
        with self.inbox.db() as db:
            db.execute(
                "UPDATE routed_messages SET state='done',decision=?,result=? WHERE account=? AND message=?",
                (action, response, account, mid),
            )

    def status_text(self, account, selected):
        return self.commands.status_text(account, selected)

    def cancel(self, account, task):
        return self.commands.cancel(account, task)

    def followup(self, account, task, mid, text):
        return self.commands.followup(account, task, mid, text)

    def reply(self, account, selected, message, peer, chat):
        return self.commands.reply(account, selected, message, peer, chat)
