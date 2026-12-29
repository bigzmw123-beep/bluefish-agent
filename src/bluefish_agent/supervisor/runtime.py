"""Durable scoped subtask journal, not another source of parent task truth."""

from dataclasses import asdict
import json
import time
import uuid
import threading
from contextlib import contextmanager, nullcontext
from ..capabilities import REGISTRY, Recovery
from .identity import task_id, invocation_id
from .states import result_status, task_phase, KNOWN

from ..contracts import AgentResult


class InvocationBlocked(RuntimeError):
    requires_review = True


class InvocationBusy(RuntimeError):
    retryable = True


class OwnershipLost(InvocationBlocked):
    pass


class DelegationRuntime:
    def __init__(self, db, *, lease_seconds=120):
        self.db = db
        self.owner = uuid.uuid4().hex
        self.lease_seconds = max(1, lease_seconds)
        self.claims = {}
        with db() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS specialist_runs(
                  id TEXT PRIMARY KEY, channel TEXT, account TEXT, principal TEXT, task TEXT,
                  agent TEXT, revision INTEGER, step INTEGER, state TEXT, owner TEXT,
                  request TEXT, action TEXT, result TEXT, replay_safe INTEGER, model_calls INTEGER,
                  created REAL, updated REAL);
                CREATE TABLE IF NOT EXISTS specialist_events(
                  id INTEGER PRIMARY KEY, run TEXT, kind TEXT, data TEXT, created REAL);
                CREATE TABLE IF NOT EXISTS specialist_tasks(
                  id TEXT PRIMARY KEY, channel TEXT, account TEXT, principal TEXT, parent TEXT,
                  agent TEXT, revision INTEGER, epoch INTEGER, state TEXT, goal TEXT,
                  refs TEXT, checkpoint TEXT, result TEXT, model_calls INTEGER,
                  created REAL, updated REAL);
                CREATE INDEX IF NOT EXISTS specialist_run_scope ON specialist_runs(channel,account,principal,task,created);
                CREATE INDEX IF NOT EXISTS specialist_task_scope ON specialist_tasks(channel,account,principal,parent,created);
            """)

        with db() as conn:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(specialist_runs)")}
            for name, sqltype in (
                ("generation", "INTEGER NOT NULL DEFAULT 0"),
                ("lease_until", "REAL NOT NULL DEFAULT 0"),
                ("recovery", "TEXT NOT NULL DEFAULT 'legacy'"),
            ):
                if name not in columns:
                    conn.execute("ALTER TABLE specialist_runs ADD COLUMN " + name + " " + sqltype)
        self.repair_projections()

    def recover(self, *, exclusive=False):
        """Unexpired claims are recoverable only under the application's process lock."""
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT id,request,replay_safe FROM specialist_runs WHERE state='running' AND (? OR lease_until<=?)",
                (int(exclusive), time.time()),
            ).fetchall()
            for identity, raw, safe in rows:
                state = "retryable" if safe else "unknown"
                conn.execute(
                    "UPDATE specialist_runs SET state=?,generation=generation+1,owner='',lease_until=0,updated=? WHERE id=?",
                    (state, time.time(), identity),
                )
                conn.execute(
                    "UPDATE specialist_tasks SET state=?,updated=? WHERE id=?",
                    (state, time.time(), task_id(json.loads(raw))),
                )
                self._event(conn, identity, "recovered", {"state": state})

    def repair_projections(self):
        with self.db() as conn:
            for identity, state, raw in conn.execute(
                "SELECT id,state,result FROM specialist_runs WHERE state IN ('completed','failed','waiting_external','needs_clarification')"
            ).fetchall():
                value = json.loads(raw)
                if not value or value.get("status") == state:
                    continue
                event = conn.execute(
                    "SELECT data FROM specialist_events WHERE run=? AND kind='parent_event' ORDER BY id DESC LIMIT 1",
                    (identity,),
                ).fetchone()
                parent = json.loads(event[0]).get("state") if event else None
                value.update(
                    status=state,
                    parent_state=parent
                    if parent in KNOWN
                    else ("completed" if state == "completed" else "needs_attention"),
                )
                conn.execute(
                    "UPDATE specialist_runs SET result=? WHERE id=?",
                    (json.dumps(value, ensure_ascii=False), identity),
                )

    @staticmethod
    def recovery_policy(request, action, recovery=None, replay_safe=None):
        capability = REGISTRY.get(action["action"])
        if action["action"] not in REGISTRY.allowed(
            request.agent, request.scope.channel, group=request.scope.principal.startswith("group:")
        ):
            raise ValueError("capability outside role or channel")
        declared = capability.recovery_for(request.scope.channel)
        policy = (
            Recovery(recovery)
            if recovery is not None
            else declared
            if replay_safe is None or replay_safe
            else Recovery.REVIEW
        )
        if policy not in (declared, Recovery.REVIEW):
            raise ValueError("recovery policy cannot expand tool guarantees")
        return policy

    def execute(
        self,
        request,
        action,
        operation,
        checkpoint,
        *,
        replay_safe=None,
        model_calls=0,
        recovery=None,
    ):
        policy = self.recovery_policy(request, action, recovery, replay_safe)
        replay_safe = policy != Recovery.REVIEW
        key, cached = self._begin(request, action, replay_safe, model_calls, recovery=policy)
        if cached:
            return cached
        try:
            with self._lease(key):
                self.assert_owner(key)
                operation()
                return self._finish(key, request, action, checkpoint())
        except BaseException as error:
            self._failure(key, error, policy)
            raise

    async def execute_async(
        self,
        request,
        action,
        operation,
        checkpoint,
        *,
        replay_safe=None,
        model_calls=0,
        recovery=None,
    ):
        policy = self.recovery_policy(request, action, recovery, replay_safe)
        replay_safe = policy != Recovery.REVIEW
        key, cached = self._begin(request, action, replay_safe, model_calls, recovery=policy)
        if cached:
            return cached
        try:
            with self._lease(key):
                self.assert_owner(key)
                await operation()
                return self._finish(key, request, action, checkpoint())
        except BaseException as error:
            self._failure(key, error, policy)
            raise

    def _begin(self, request, action, replay_safe, model_calls, recovery=None):
        policy = self.recovery_policy(request, action, recovery, replay_safe)
        replay_safe = policy != Recovery.REVIEW
        if action.get("action") not in request.allowed_actions:
            raise ValueError("capability outside delegation")
        scope = request.scope
        key = invocation_id(request, action)
        now = time.time()
        with self.db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            old = conn.execute(
                "SELECT state,result,generation FROM specialist_runs WHERE id=?", (key,)
            ).fetchone()
            if old and old[0] in ("completed", "waiting_external", "needs_clarification"):
                value = json.loads(old[1])
                value["references"] = tuple(value.get("references", []))
                return key, AgentResult(**value)
            if old and old[0] == "running":
                raise InvocationBusy("子任务正在运行，等待当前执行结束")
            if old and old[0] in ("unknown", "failed"):
                raise InvocationBlocked("子任务已执行或结果待核对，不重复调用")
            child_calls = model_calls if not old else 0
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name='model_requests'").fetchone():
                actual = conn.execute(
                    "SELECT count(*) FROM model_requests WHERE child=? AND step=?",
                    (task_id(request), request.step),
                ).fetchone()[0]
                model_calls = actual or model_calls
                if actual:
                    child_calls = (
                        0
                        if conn.execute(
                            "SELECT 1 FROM specialist_tasks WHERE id=?", (task_id(request),)
                        ).fetchone()
                        else actual
                    )
                conn.execute(
                    "UPDATE model_requests SET disposition='used' WHERE child=? AND step=? AND disposition='returned'",
                    (task_id(request), request.step),
                )
            generation = old[2] + 1 if old else 1
            self.claims[key] = generation
            if old:
                conn.execute(
                    "UPDATE specialist_runs SET state='running',owner=?,updated=?,generation=?,lease_until=?,recovery=? WHERE id=?",
                    (self.owner, now, generation, now + self.lease_seconds, policy.value, key),
                )
            else:
                conn.execute(
                    "INSERT INTO specialist_runs(id,channel,account,principal,task,agent,revision,step,state,owner,request,action,result,replay_safe,model_calls,created,updated,generation,lease_until,recovery) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        key,
                        scope.channel,
                        scope.account,
                        scope.principal,
                        scope.task,
                        request.agent,
                        request.revision,
                        request.step,
                        "running",
                        self.owner,
                        json.dumps(asdict(request), ensure_ascii=False),
                        json.dumps(action, ensure_ascii=False),
                        "{}",
                        int(replay_safe),
                        model_calls,
                        now,
                        now,
                        generation,
                        now + self.lease_seconds,
                        policy.value,
                    ),
                )
            self._event(conn, key, "started", {"agent": request.agent})
            conn.execute(
                "INSERT INTO specialist_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET state='active',model_calls=model_calls+excluded.model_calls,updated=excluded.updated",
                (
                    self._task_id(request),
                    scope.channel,
                    scope.account,
                    scope.principal,
                    scope.task,
                    request.agent,
                    request.revision,
                    request.epoch,
                    "active",
                    request.goal,
                    json.dumps(request.material_refs),
                    "{}",
                    "{}",
                    child_calls,
                    now,
                    now,
                ),
            )
        return key, None

    def _finish(self, key, request, action, state):
        self.assert_owner(key)
        status = result_status(state)
        result = AgentResult(status, action["action"], state, request.material_refs)
        with self.db() as conn:
            updated = conn.execute(
                "UPDATE specialist_runs SET state=?,result=?,updated=?,lease_until=0 WHERE id=? AND owner=? AND generation=? AND state='running' AND lease_until>?",
                (
                    result.status,
                    json.dumps(asdict(result), ensure_ascii=False),
                    time.time(),
                    key,
                    self.owner,
                    self.claims[key],
                    time.time(),
                ),
            )
            if updated.rowcount != 1:
                raise OwnershipLost("执行归属已变化，拒绝提交旧结果")
            self._event(conn, key, result.status, {"parent_state": state})
            phase = task_phase(state, action["action"], request.agent)
            conn.execute(
                "UPDATE specialist_tasks SET state=?,checkpoint=?,result=?,updated=? WHERE id=?",
                (
                    phase,
                    json.dumps(
                        {"step": request.step, "action": action["action"], "parent_state": state}
                    ),
                    json.dumps(asdict(result), ensure_ascii=False),
                    time.time(),
                    self._task_id(request),
                ),
            )
        return result

    def _failure(self, key, error, policy):
        state = (
            "retryable"
            if getattr(error, "retryable", False)
            else "unknown"
            if policy != Recovery.READ or getattr(error, "requires_review", False)
            else "failed"
        )
        with self.db() as conn:
            updated = conn.execute(
                "UPDATE specialist_runs SET state=?,updated=?,lease_until=0 WHERE id=? AND owner=? AND generation=? AND state='running' AND lease_until>?",
                (state, time.time(), key, self.owner, self.claims.get(key, -1), time.time()),
            )
            if updated.rowcount != 1:
                return
            self._event(conn, key, "paused", {"type": type(error).__name__, "state": state})
            payload = json.loads(
                conn.execute("SELECT request FROM specialist_runs WHERE id=?", (key,)).fetchone()[0]
            )
            scope = payload["scope"]
            conn.execute(
                "UPDATE specialist_tasks SET state=?,updated=? WHERE channel=? AND account=? AND principal=? AND parent=? AND agent=? AND revision=? AND epoch=? AND goal=?",
                (
                    state,
                    time.time(),
                    scope["channel"],
                    scope["account"],
                    scope["principal"],
                    scope["task"],
                    payload["agent"],
                    payload["revision"],
                    payload["epoch"],
                    payload["goal"],
                ),
            )

    def sync_parent(self, scope, state, connection=None):
        result_status(state)
        with self.db() if connection is None else nullcontext(connection) as conn:
            rows = conn.execute(
                "SELECT id,result FROM specialist_runs WHERE channel=? AND account=? AND principal=? AND task=? AND state IN ('waiting_external','needs_clarification')",
                (scope.channel, scope.account, scope.principal, scope.task),
            ).fetchall()
            if state in ("searching", "resuming", "completed", "cancelled"):
                for identity, raw in rows:
                    value = json.loads(raw)
                    value.update(status=result_status(state), parent_state=state)
                    conn.execute(
                        "UPDATE specialist_runs SET state=?,result=?,updated=? WHERE id=?",
                        (
                            value["status"],
                            json.dumps(value, ensure_ascii=False),
                            time.time(),
                            identity,
                        ),
                    )
                    self._event(conn, identity, "parent_event", {"state": state})
                phase = (
                    "cancelled"
                    if state == "cancelled"
                    else "completed"
                    if state == "completed"
                    else "resumed"
                )
                allowed = (
                    ("active", "planning", "waiting_external", "needs_clarification")
                    if state in ("completed", "cancelled")
                    else ("waiting_external", "needs_clarification")
                )
                conn.execute(
                    "UPDATE specialist_tasks SET state=?,result=json_set(result,'$.status',?,'$.parent_state',?),checkpoint=json_set(checkpoint,'$.parent_state',?),updated=? WHERE channel=? AND account=? AND principal=? AND parent=? AND state IN ("
                    + ",".join("?" for _ in allowed)
                    + ")",
                    (
                        phase,
                        result_status(state),
                        state,
                        state,
                        time.time(),
                        scope.channel,
                        scope.account,
                        scope.principal,
                        scope.task,
                        *allowed,
                    ),
                )

    def tasks(self, scope):
        with self.db() as conn:
            rows = conn.execute(
                "SELECT id,agent,state,goal,refs,checkpoint,model_calls FROM specialist_tasks WHERE channel=? AND account=? AND principal=? AND parent=? ORDER BY created",
                (scope.channel, scope.account, scope.principal, scope.task),
            ).fetchall()
        return [
            dict(zip(("id", "agent", "state", "goal", "refs", "checkpoint", "model_calls"), row))
            for row in rows
        ]

    _task_id = staticmethod(task_id)

    def assert_owner(self, key):
        with self.db() as conn:
            row = conn.execute(
                "SELECT 1 FROM specialist_runs WHERE id=? AND owner=? AND generation=? AND state='running' AND lease_until>?",
                (key, self.owner, self.claims.get(key, -1), time.time()),
            ).fetchone()
        if not row:
            raise OwnershipLost("执行归属或租约已失效")

    def renew(self, key):
        with self.db() as conn:
            return (
                conn.execute(
                    "UPDATE specialist_runs SET lease_until=? WHERE id=? AND owner=? AND generation=? AND state='running' AND lease_until>?",
                    (
                        time.time() + self.lease_seconds,
                        key,
                        self.owner,
                        self.claims.get(key, -1),
                        time.time(),
                    ),
                ).rowcount
                == 1
            )

    @contextmanager
    def _lease(self, key):
        stop = threading.Event()

        def heartbeat():
            while not stop.wait(self.lease_seconds / 3):
                try:
                    if not self.renew(key):
                        return
                except Exception:
                    return

        thread = threading.Thread(target=heartbeat, daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join(timeout=1)

    def list(self, scope):
        with self.db() as conn:
            rows = conn.execute(
                "SELECT id,agent,state,revision,step,model_calls FROM specialist_runs WHERE channel=? AND account=? AND principal=? AND task=? ORDER BY created",
                (scope.channel, scope.account, scope.principal, scope.task),
            ).fetchall()
        return [
            dict(zip(("id", "agent", "state", "revision", "step", "model_calls"), row))
            for row in rows
        ]

    @staticmethod
    def _event(conn, run, kind, data):
        conn.execute(
            "INSERT INTO specialist_events(run,kind,data,created) VALUES(?,?,?,?)",
            (run, kind, json.dumps(data), time.time()),
        )
