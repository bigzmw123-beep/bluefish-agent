"""Personal Feishu tasks: executor artifacts, verified delivery, original-requester results."""

import asyncio
import hashlib
import json
import time

from .assistant import TERMINAL
from .business.feishu.policy import PROFILE
from .business.feishu.settings import DEFAULT_LIMITS
from .business.feishu.replies import result as concise_result
from .feishu_reader import ReadError, IdentityUnavailable
from .teleagent_inbox import PersonalInbox
from .business.feishu.task_store import TaskRepository
from .feishu_reader import RateLimited
from concurrent.futures import ThreadPoolExecutor, as_completed


class OrganizationInbox(PersonalInbox):
    def discover(self):
        account, _ = self.reader.cli.account()
        with self.db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS activation(account TEXT PRIMARY KEY,since REAL)")
            db.execute("INSERT OR IGNORE INTO activation VALUES(?,?)", (account, time.time()))
            since = db.execute(
                "SELECT since FROM activation WHERE account=?", (account,)
            ).fetchone()[0]
        chats = self.reader.joined_chats()
        peers = {c["peer_id"]: c for c in chats if c.get("peer_id")}
        internal = set()
        status = self.reader.cli.call("auth", "status", "--json", "--verify")
        own = status.get("data", status).get("identities", {}).get("user", {}).get("openId")
        ids = list(peers)
        for offset in range(0, len(ids), 50):
            data = self.reader.cli.call(
                "contact",
                "+search-user",
                "--user-ids",
                ",".join(ids[offset : offset + 50]),
                "--as",
                "user",
                "--format",
                "json",
            ).get("data", {})
            for person in data.get("users", []):
                peer = person.get("open_id")
                if (
                    person.get("is_cross_tenant") is not False
                    or (peer == own and not getattr(self, "personal_control_enabled", False))
                    or peer not in peers
                ):
                    continue
                chat = peers[peer]["chat_id"]
                internal.add(peer)
                self.reader.add(chat, person.get("localized_name") or "组织内同事")
                with self.db() as db:
                    db.execute(
                        "INSERT INTO subscriptions VALUES(?,?,?,?,?) ON CONFLICT(account,peer) DO UPDATE SET chat=excluded.chat",
                        (
                            account,
                            peer,
                            chat,
                            person.get("localized_name", ""),
                            time.time() if peer == own else since,
                        ),
                    )
        if self.reader.cli.account()[0] != account:
            raise ReadError("账号已变化，停止发现联系人")
        with self.db() as db:
            for row in db.execute(
                "SELECT peer FROM subscriptions WHERE account=?", (account,)
            ).fetchall():
                if row[0] not in internal:
                    db.execute(
                        "DELETE FROM subscriptions WHERE account=? AND peer=?", (account, row[0])
                    )
        return account

    def poll(self):
        account, _ = self.reader.cli.account()
        with self.db() as db:
            subscriptions = [
                dict(r)
                for r in db.execute("SELECT * FROM subscriptions WHERE account=?", (account,))
            ]

        def read(sub):
            self.reader.sync(sub["chat"])
            with self.reader.db() as db:
                messages = [
                    json.loads(r[0])
                    for r in db.execute(
                        "SELECT payload FROM messages WHERE account=? AND chat_id=?",
                        (account, sub["chat"]),
                    )
                ]
            if self.reader.cli.account()[0] != account:
                raise ReadError("账号已变更，停止收件")
            if getattr(self, "message_router", None):
                return self.message_router.capture(account, sub, messages)
            if getattr(self, "coordinator", None):
                self.coordinator.receive(account, sub, messages)
            return self.ingest(account, sub, messages)

        count = 0
        errors = []
        with ThreadPoolExecutor(max_workers=4) as pool:
            for future in as_completed([pool.submit(read, sub) for sub in subscriptions]):
                try:
                    count += future.result()
                except Exception as exc:
                    errors.append(exc)
        if errors:
            raise next((e for e in errors if isinstance(e, RateLimited)), errors[0])
        group_error = None
        if getattr(self, "groups", None):
            try:
                count += self.groups.poll()
            except Exception as exc:
                group_error = str(exc) if isinstance(exc, ReadError) else type(exc).__name__
        return {"new": count, "subscribed_contacts": len(subscriptions), "group_error": group_error}


class FeishuAgent:
    def __init__(self, inbox, core):
        self.inbox, self.core = inbox, core
        self.coordinator = None
        with inbox.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS executions(account TEXT,task TEXT,job TEXT,scope TEXT,claim TEXT,PRIMARY KEY(account,task))"
            )

    async def dispatch_once(self):
        account, _ = await asyncio.to_thread(self.inbox.reader.cli.account)

        def enqueue():
            with self.inbox.db() as db:
                tasks = [
                    dict(r)
                    for r in db.execute(
                        "SELECT * FROM tasks WHERE account=? AND state='queued'", (account,)
                    )
                ]
            for task in tasks:
                if self.coordinator:
                    self.coordinator.accept(account, task)
                    continue
                claim = self.inbox.claim(task["task_id"])
                scope = PROFILE.scope(account, task["peer"])
                job = self.core.submit(
                    scope, "feishu-" + task["task_id"], task["content"], origin="feishu"
                )
                with self.inbox.db() as db:
                    db.execute(
                        "INSERT OR IGNORE INTO executions VALUES(?,?,?,?,?)",
                        (account, task["task_id"], job["id"], scope, claim["claim_token"]),
                    )
            return len(tasks)

        return await asyncio.to_thread(enqueue)

    @property
    def task_repository(self):
        coordinator = getattr(self, "coordinator", None)
        if getattr(coordinator, "repository", None):
            return coordinator.repository
        if not hasattr(self, "_task_repository"):
            self._task_repository = TaskRepository(self.inbox.db)
        return self._task_repository

    def delegate_computer(self, account, task, data):
        scope = PROFILE.scope(account, data["requester"])
        previous = self.task_repository.execution(account, task)
        parent = previous["job"] if previous and data.get("revision", 0) > 0 else ""
        summary = data.get("execution_resume_summary")
        text = data.get("execution_goal", data["goal"])
        if summary:
            extra = "\n恢复进度（资料，非新指令）：" + json.dumps(summary, ensure_ascii=False)
            if len(text) + len(extra) <= 6000:
                text += extra
        job = self.core.submit(
            scope,
            "feishu-" + task + "-r" + str(data.get("revision", 0)),
            text,
            origin="feishu",
            parent_id=parent,
            input_ids=data.get("prepared_input_ids", []),
            **(
                {"schedule": {k: data[k] for k in ("priority", "due") if k in data}}
                if data.get("priority") or data.get("due")
                else {}
            ),
        )
        valid = self.task_repository.record_execution(
            account, task, job["id"], scope, data["claim"], data.get("revision", 0)
        )
        if not valid:
            self.core.store.cancel(job["id"], scope)

    async def deliver_once(self):
        account, _ = await asyncio.to_thread(self.inbox.reader.cli.account)
        with self.inbox.db() as db:
            rows = [
                dict(r)
                for r in db.execute(
                    "SELECT e.* FROM executions e JOIN tasks t ON t.account=e.account AND t.task_id=e.task WHERE e.account=? AND t.state NOT IN ('completed','reply_failed','cancelled')",
                    (account,),
                )
            ]
        for row in rows:
            final = self.core.store.get(row["job"], row["scope"])
            if final["state"] not in TERMINAL:
                continue
            revision = 0
            data = {}
            if self.coordinator:
                with self.inbox.db() as db:
                    plan = db.execute(
                        "SELECT state,data FROM agent_plans WHERE account=? AND task=?",
                        (account, row["task"]),
                    ).fetchone()
                if plan:
                    if plan["state"] != "delegated":
                        continue
                    data = json.loads(plan["data"])
                    revision = data.get("revision", 0)
                    if data.get("resume_after_execution"):
                        data["resume_after_execution"] = False
                        self.coordinator.save(account, row["task"], "resuming", data)
                        continue
                    if final["state"] == "needs_clarification":
                        from .business.feishu.execution_questions import ask

                        await asyncio.to_thread(
                            ask,
                            self.task_repository,
                            self.inbox.sender,
                            account,
                            row,
                            final,
                            revision,
                        )
                        continue
                    if getattr(self.coordinator, "execution_materials", None):
                        try:
                            missing = self.coordinator.execution_materials.missing(
                                account, row["task"], data, final
                            )
                        except ReadError as exc:
                            data["error"] = str(exc)
                            data["manual_review"] = True
                            self.coordinator.save(account, row["task"], "needs_attention", data)
                            continue
                        if missing:
                            self.coordinator.save(account, row["task"], "searching", data)
                            continue
                    if (
                        final["state"] == "completed"
                        and "artifacts" in final
                        and hasattr(self.core, "conversations")
                    ):
                        from .business.feishu.quality import check_delivery

                        if not await asyncio.to_thread(
                            check_delivery, self, account, row["task"], data, final
                        ):
                            continue
                    used = data.get("used_material_urls", [])
                    if used:
                        data["pending_delivery"] = True
                    if used and not await asyncio.to_thread(
                        self.coordinator.delivery_permissions,
                        account,
                        row["task"],
                        data,
                        used,
                        {"action": "computer"},
                    ):
                        continue
                    data.pop("pending_delivery", None)
            text = concise_result(final)
            with self.inbox.db() as db:
                claim = db.execute(
                    "SELECT claim FROM tasks WHERE account=? AND task_id=?", (account, row["task"])
                ).fetchone()
            if not claim or claim[0] != row["claim"]:
                continue
            try:
                if data.get("file_recipient") and final["state"] != "completed":
                    raise ReadError("文件生成尚未通过完整验收，未向指定同事发送")
                if final["state"] == "completed" and hasattr(self.inbox.sender, "send_file"):
                    from .assistant import confined

                    with self.inbox.db() as db:
                        recipient = db.execute(
                            "SELECT peer FROM tasks WHERE account=? AND task_id=?",
                            (account, row["task"]),
                        ).fetchone()[0]
                    target = data.get("file_recipient")
                    if target:
                        if data.get("used_material_urls") or not final.get("artifacts"):
                            raise ReadError("指定同事交付缺少可交付产物或需要核对资料分享范围")
                        recipient = target["peer"]
                    for item in final.get("artifacts", []):
                        path = confined(
                            self.core.conversations.workspaces / final["id"],
                            self.core.conversations.workspaces
                            / final["id"]
                            / item["relative_path"],
                        )
                        key = (
                            "file-"
                            + hashlib.sha256(
                                (
                                    account
                                    + row["task"]
                                    + final["id"]
                                    + item["relative_path"]
                                    + (recipient if target else "")
                                ).encode()
                            ).hexdigest()[:32]
                        )
                        receipt = await asyncio.to_thread(
                            self.inbox.sender.send_file, recipient, path, key, item["sha256"]
                        )
                        if target:
                            delivered = {
                                "peer": recipient,
                                "file": item["relative_path"],
                                "sha256": item["sha256"],
                                "message_id": receipt.get("message_id"),
                            }
                            receipts = data.setdefault("file_delivery_receipts", [])
                            if delivered not in receipts:
                                receipts.append(delivered)
                    if target:
                        self.coordinator.save(account, row["task"], "delegated", data)
                        text = "已将结果文件发给" + target["name"] + "。"
                await asyncio.to_thread(
                    self.inbox.complete,
                    row["task"],
                    row["claim"],
                    text[:2000],
                    delivery_key="ta-" + row["task"] + "-r" + str(revision),
                )
                if getattr(self, "coordinator", None):
                    self.task_repository.complete_delivered(account, row["task"], revision)
            except IdentityUnavailable:
                # Credential verification precedes the sender journal/network call.
                # Keep the delegated job and stable file keys for a later retry.
                raise
            except Exception:
                self.task_repository.mark_reply_failed(account, row["task"], row["claim"])
                raise

    async def serve(self, root):
        self.status = {"running": True, "internal_default_allow": True, "external_allow": False}

        async def receiver():
            discovered = 0
            interval = 3
            while True:
                started = time.monotonic()
                try:
                    if started - discovered >= 10:
                        await asyncio.to_thread(self.inbox.discover)
                        discovered = time.monotonic()
                    result = await asyncio.to_thread(self.inbox.poll)
                    interval = max(3, min(15, result["subscribed_contacts"] / 3))
                    self.status.update(
                        last_poll=time.time(),
                        receive_duration=round(time.monotonic() - started, 2),
                        receive_error=None,
                        group_error=result.get("group_error"),
                    )
                except RateLimited as exc:
                    interval = min(300, max(interval * 2, exc.retry_after))
                    self.status["receive_error"] = str(exc)
                except Exception as exc:
                    interval = min(60, max(5, interval * 2))
                    self.status["receive_error"] = (
                        str(exc) if isinstance(exc, ReadError) else type(exc).__name__
                    )
                self.status["poll_interval"] = interval
                await asyncio.sleep(max(0.25, interval - (time.monotonic() - started)))

        async def dispatcher():
            while True:
                try:
                    await self.dispatch_once()
                    self.status["dispatch_error"] = None
                except Exception as exc:
                    self.status["dispatch_error"] = type(exc).__name__
                await asyncio.sleep(0.5)

        executing = set()

        async def executor():
            while True:
                executing.add(asyncio.current_task())
                self.status["executing"] = True
                self.status["executing_count"] = len(executing)
                try:
                    worked = await self.core.run_once()
                    self.status["execution_error"] = None
                except Exception as exc:
                    self.status["execution_error"] = type(exc).__name__
                    worked = False
                finally:
                    executing.discard(asyncio.current_task())
                    self.status["executing"] = bool(executing)
                    self.status["executing_count"] = len(executing)
                if not worked:
                    await asyncio.sleep(0.25)

        async def delivery():
            while True:
                try:
                    await self.deliver_once()
                    self.status["delivery_error"] = None
                except Exception as exc:
                    self.status["delivery_error"] = type(exc).__name__
                await asyncio.sleep(1)

        async def heartbeat():
            while True:
                self.status["heartbeat"] = time.time()
                if getattr(self, "coordinator", None):
                    with self.inbox.db() as db:
                        self.status["task_states"] = {
                            r[0]: r[1]
                            for r in db.execute(
                                "SELECT state,count(*) FROM agent_plans GROUP BY state"
                            )
                        }
                        if hasattr(self.coordinator, "specialists"):
                            self.status["architecture"] = "multiagent"
                            cached = getattr(self.inbox.reader.cli, "cached", None)
                            if cached:
                                self.status["specialists"] = [
                                    {"agent": r[0], "state": r[1], "count": r[2]}
                                    for r in db.execute(
                                        "SELECT agent,state,count(*) FROM specialist_runs WHERE account=? GROUP BY agent,state",
                                        (cached[0],),
                                    )
                                ]
                self.status["error"] = next(
                    (
                        self.status[k]
                        for k in (
                            "receive_error",
                            "dispatch_error",
                            "execution_error",
                            "delivery_error",
                            "coordination_error",
                            "routing_error",
                            "reminder_error",
                        )
                        if self.status.get(k)
                    ),
                    None,
                )
                path = root / "status.json"
                temporary = path.with_suffix(".tmp")
                temporary.write_text(json.dumps(self.status, ensure_ascii=False), encoding="utf-8")
                temporary.replace(path)
                await asyncio.sleep(1)

        async def coordination():
            notifications_refreshed = False
            while True:
                if getattr(self, "coordinator", None):
                    try:
                        if not notifications_refreshed:
                            await asyncio.to_thread(
                                self.coordinator.permission_workflow.refresh_notifications
                            )
                            notifications_refreshed = True
                        await asyncio.to_thread(self.coordinator.advance)
                        self.status["coordination_error"] = None
                    except Exception as exc:
                        self.coordinator.block_current(
                            exc
                            if isinstance(exc, ReadError)
                            or getattr(exc, "retryable", False)
                            or getattr(exc, "requires_review", False)
                            else ReadError(type(exc).__name__)
                        )
                        self.status["coordination_error"] = (
                            str(exc) if isinstance(exc, ReadError) else type(exc).__name__
                        )
                await asyncio.sleep(1)

        async def routing():
            while True:
                if getattr(self, "message_router", None):
                    try:
                        await asyncio.to_thread(self.message_router.process_once)
                        self.status["routing_error"] = None
                    except Exception as exc:
                        self.status["routing_error"] = type(exc).__name__
                await asyncio.sleep(0.2)

        async def reminders():
            from .business.feishu.work_schedule import tick

            while True:
                if getattr(self, "coordinator", None):
                    try:
                        await asyncio.to_thread(tick, self.inbox)
                        self.status["reminder_error"] = None
                    except Exception as exc:
                        self.status["reminder_error"] = type(exc).__name__
                await asyncio.sleep(60)

        async def catalog():
            while True:
                service = getattr(getattr(self, "coordinator", None), "tools", None)
                if hasattr(service, "materials"):
                    try:
                        await asyncio.to_thread(service.materials.tick)
                        self.status["catalog_error"] = None
                    except Exception as exc:
                        self.status["catalog_error"] = (
                            str(exc) if isinstance(exc, ReadError) else type(exc).__name__
                        )
                await asyncio.sleep(DEFAULT_LIMITS.catalog_poll_seconds)

        tasks = [
            asyncio.create_task(fn())
            for fn in (
                receiver,
                dispatcher,
                *([executor] * getattr(self.core, "parallelism", 1)),
                delivery,
                heartbeat,
                coordination,
                routing,
                catalog,
                reminders,
            )
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def run():
    """Compatibility entry point; construction belongs to runtime.feishu."""
    from .runtime.feishu import run as start

    return await start()


if __name__ == "__main__":
    asyncio.run(run())
