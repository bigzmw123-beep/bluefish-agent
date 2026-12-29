"""Scoped parent-task mutations. Parsing and platform calls stay in business services."""

from contextlib import contextmanager
import json
import secrets
from ...agent_core.state import StateStore
from .policy import STATES


def add_requirement(data, mid, text):
    from .work_schedule import schedule
    import time

    data.update(schedule(text, time.time()))
    data.setdefault("original_goal", data["goal"])
    data.setdefault("requirements", []).append({"message_id": mid, "text": text})
    data["goal"] = (
        data["original_goal"] + "\n补充要求：" + "\n".join(r["text"] for r in data["requirements"])
    )
    data["revision"] = data.get("revision", 0) + 1
    data["claim"] = secrets.token_urlsafe(24)
    data["checked"] = []


class TaskRepository:
    def __init__(self, db, observer=None):
        self.db, self.observer = db, observer
        self.states = StateStore(db, STATES)

    def save(self, account, task, state, data, guard=None):
        return self.states.save(
            account,
            task,
            state,
            data,
            guard=lambda previous, stored: (
                self.valid(previous, stored, state, data)
                and (guard is None or guard(previous, stored))
            ),
            after_save=lambda conn: self.notify(conn, account, task, state, data),
        )

    @staticmethod
    def valid(previous, stored, state, data):
        revision, old = data.get("revision", 0), stored.get("revision", 0)
        return (
            not (previous == "cancelled" and state != "cancelled")
            and not (previous == "completed" and state != "completed" and revision <= old)
            and revision >= old
            and not (
                stored.get("requester")
                and data.get("requester")
                and stored["requester"] != data["requester"]
            )
        )

    def notify(self, conn, account, task, state, data):
        if self.observer:
            self.observer(account, task, data, state, connection=conn)

    def bind(self, conn, account, task):
        return TaskTransaction(self, conn, account, task)

    @contextmanager
    def edit(self, account, task):
        if not account or not task:
            raise ValueError("task scope required")
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            yield TaskTransaction(self, conn, account, task)

    def get(self, account, task):
        with self.db() as conn:
            return conn.execute(
                "SELECT state,data FROM agent_plans WHERE account=? AND task=?", (account, task)
            ).fetchone()

    def status(self, account, task):
        with self.db() as conn:
            tx = TaskTransaction(self, conn, account, task)
            return tx.transport(), tx.execution()

    def next(self, account):
        with self.db() as conn:
            return conn.execute(
                "SELECT * FROM agent_plans WHERE account=? AND state IN ('searching','resuming','acting') ORDER BY coalesce(json_extract(data,'$.priority'),0) DESC, coalesce(json_extract(data,'$.due'),1e20), coalesce(json_extract(data,'$.advanced_at'),0),rowid LIMIT 1",
                (account,),
            ).fetchone()

    def waiting(self, account):
        with self.db() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM agent_plans WHERE account=? AND state IN ('waiting','waiting_permission','needs_clarification')",
                    (account,),
                )
            ]

    def claim(self, account, task, token, data):
        with self.edit(account, task) as tx:
            updated = tx.conn.execute(
                "UPDATE tasks SET state='running',claim=? WHERE account=? AND task_id=? AND state='queued'",
                (token, account, task),
            ).rowcount
            if not updated:
                raise ValueError("task already claimed")
            if not tx.save_plan(data, "searching"):
                raise ValueError("task phase no longer claimable")

    def inputs(self, account, task):
        with self.db() as conn:
            if not conn.execute(
                "SELECT 1 FROM sqlite_master WHERE name='task_material_inputs'"
            ).fetchone():
                return []
            return conn.execute(
                "SELECT input,data FROM task_material_inputs WHERE account=? AND task=?",
                (account, task),
            ).fetchall()

    def forget_reply(self, account, mid):
        with self.db() as conn:
            conn.execute("DELETE FROM agent_replies WHERE account=? AND message=?", (account, mid))

    def resume_permission(self, conn, account, task):
        row = conn.execute(
            "SELECT data FROM agent_plans WHERE account=? AND task=? AND state='waiting_permission'",
            (account, task),
        ).fetchone()
        if row:
            data = json.loads(row[0])
            data["delegation_epoch"] = data.get("delegation_epoch", 0) + 1
            TaskTransaction(self, conn, account, task).save_plan(
                data, "resuming", allowed_from=("waiting_permission",)
            )

    def repair_deliveries(self):
        with self.db() as conn:
            rows = conn.execute(
                "SELECT p.account,p.task,p.data FROM agent_plans p JOIN tasks t ON t.account=p.account AND t.task_id=p.task WHERE p.state='delegated' AND t.state='completed'"
            ).fetchall()
            for account, task, raw in rows:
                TaskTransaction(self, conn, account, task).save_plan(
                    json.loads(raw), "completed", allowed_from=("delegated",)
                )

    def resume_attention(self, account):
        with self.db() as conn:
            rows = conn.execute(
                "SELECT task,data FROM agent_plans WHERE account=? AND state='needs_attention' AND coalesce(json_extract(data,'$.manual_review'),0)=0",
                (account,),
            ).fetchall()
            for task, raw in rows:
                TaskTransaction(self, conn, account, task).save_plan(
                    json.loads(raw), "searching", allowed_from=("needs_attention",)
                )

    def mark_reply_failed(self, account, task, claim):
        with self.db() as conn:
            conn.execute(
                "UPDATE tasks SET state='reply_failed' WHERE account=? AND task_id=? AND claim=? AND state NOT IN ('completed','cancelled')",
                (account, task, claim),
            )

    def complete_delivered(self, account, task, revision):
        with self.edit(account, task) as tx:
            plan = tx.plan()
            transport = tx.transport()
            if (
                plan
                and plan["state"] == "delegated"
                and transport
                and transport["state"] == "completed"
            ):
                data = json.loads(plan["data"])
                if data.get("revision", 0) == revision:
                    tx.save_plan(data, "completed", expected_revision=revision)

    def execution(self, account, task):
        with self.db() as conn:
            return conn.execute(
                "SELECT job,scope FROM executions WHERE account=? AND task=?", (account, task)
            ).fetchone()

    def record_execution(self, account, task, job, scope, claim, revision):
        with self.edit(account, task) as tx:
            if not tx.can_update(revision, ("acting", "searching", "resuming")):
                return False
            tx.conn.execute(
                "INSERT INTO executions VALUES(?,?,?,?,?) ON CONFLICT(account,task) DO UPDATE SET job=excluded.job,scope=excluded.scope,claim=excluded.claim",
                (account, task, job, scope, claim),
            )
            return True


class TaskTransaction:
    def __init__(self, repository, conn, account, task):
        self.repository, self.conn, self.account, self.task = repository, conn, account, task

    def plan(self):
        return self.conn.execute(
            "SELECT state,data FROM agent_plans WHERE account=? AND task=?",
            (self.account, self.task),
        ).fetchone()

    def execution(self):
        return self.conn.execute(
            "SELECT job,scope FROM executions WHERE account=? AND task=?", (self.account, self.task)
        ).fetchone()

    def transport(self):
        return self.conn.execute(
            "SELECT * FROM tasks WHERE account=? AND task_id=?", (self.account, self.task)
        ).fetchone()

    def can_update(self, revision=None, allowed_from=None):
        old = self.plan()
        return bool(
            old
            and (allowed_from is None or old["state"] in allowed_from)
            and (revision is None or json.loads(old["data"]).get("revision", 0) == revision)
        )

    def save_plan(self, data, state=None, *, expected_revision=None, allowed_from=None):
        old = self.plan()
        state = state or old["state"]
        if state not in STATES:
            raise ValueError("unknown task state")
        if old:
            stored = json.loads(old["data"])
            if not self.repository.valid(old["state"], stored, state, data):
                return False
            if not self.can_update(expected_revision, allowed_from):
                return False
        elif allowed_from or expected_revision is not None:
            return False
        raw = json.dumps(data, ensure_ascii=False)
        if old:
            self.conn.execute(
                "UPDATE agent_plans SET state=?,data=? WHERE account=? AND task=?",
                (state, raw, self.account, self.task),
            )
        else:
            self.conn.execute(
                "INSERT INTO agent_plans VALUES(?,?,?,?)", (self.account, self.task, state, raw)
            )
        self.repository.notify(self.conn, self.account, self.task, state, data)
        return True

    def update_task(self, **fields):
        if not fields or set(fields) - {"state", "content", "claim"}:
            raise ValueError("invalid transport mutation")
        self.conn.execute(
            "UPDATE tasks SET "
            + ",".join(k + "=?" for k in fields)
            + " WHERE account=? AND task_id=?",
            (*fields.values(), self.account, self.task),
        )

    def add_requirement(self, mid, text):
        return bool(
            self.conn.execute(
                "INSERT OR IGNORE INTO task_requirements VALUES(?,?,?,?)",
                (self.account, self.task, mid, text),
            ).rowcount
        )

    def append_queued(self, text):
        self.conn.execute(
            "UPDATE tasks SET content=content || ? WHERE account=? AND task_id=?",
            ("\n补充要求：" + text, self.account, self.task),
        )

    def archive_reply(self, mid):
        return bool(
            self.conn.execute(
                "INSERT OR IGNORE INTO agent_replies VALUES(?,?)", (self.account, mid)
            ).rowcount
        )

    def cancel_materials(self):
        if self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name='material_requests'"
        ).fetchone():
            self.conn.execute(
                "UPDATE material_requests SET state='cancelled' WHERE account=? AND task=?",
                (self.account, self.task),
            )
