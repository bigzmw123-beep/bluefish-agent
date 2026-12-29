"""Model-attempt accounting, independent of successful tool dispatch."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict
import json
import time
import uuid

from ..supervisor.identity import task_id

OBSERVER = ContextVar("model_observer", default=None)


class ModelTelemetry:
    def __init__(self, db, channel, account):
        self.db, self.channel, self.account = db, channel, account
        with db() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS model_requests(
                  id TEXT PRIMARY KEY, channel TEXT, account TEXT, principal TEXT, parent TEXT,
                  agent TEXT, revision INTEGER, epoch INTEGER, step INTEGER, child TEXT,
                  model TEXT, provider TEXT, source TEXT, state TEXT, disposition TEXT,
                  started REAL, duration_ms REAL, input_chars INTEGER,
                  prompt_tokens INTEGER, completion_tokens INTEGER, total_tokens INTEGER,
                  cached_tokens INTEGER, error_type TEXT);
                CREATE INDEX IF NOT EXISTS model_request_scope ON model_requests(channel,account,principal,parent,agent);
            """)

    @contextmanager
    def bind(self, request=None, *, principal="", parent="", agent="", source="http", account=None):
        payload = asdict(request) if request else None
        context = {
            "account": request.scope.account if request else account or self.account,
            "channel": request.scope.channel if request else self.channel,
            "principal": request.scope.principal if request else principal,
            "parent": request.scope.task if request else parent,
            "agent": request.agent if request else agent,
            "revision": request.revision if request else 0,
            "epoch": request.epoch if request else 0,
            "step": request.step if request else 0,
            "child": task_id(request) if request else "",
            "source": source,
            "request": payload,
        }
        observation = Observation(self, context)
        token = OBSERVER.set(observation)
        try:
            yield observation
        finally:
            OBSERVER.reset(token)

    def totals(self, principal, parent):
        with self.db() as conn:
            row = conn.execute(
                "SELECT count(*),sum(state='failed'),sum(duration_ms),sum(prompt_tokens),sum(completion_tokens),sum(total_tokens),sum(total_tokens IS NULL) FROM model_requests WHERE channel=? AND account=? AND principal=? AND parent=?",
                (self.channel, self.account, principal, parent),
            ).fetchone()
        return dict(
            zip(
                (
                    "attempts",
                    "failed",
                    "duration_ms",
                    "prompt_tokens",
                    "completion_tokens",
                    "total_tokens",
                    "usage_unknown",
                ),
                row,
            )
        )

    def discard(self, identity, reason="superseded"):
        with self.db() as conn:
            row = conn.execute(
                "SELECT child FROM model_requests WHERE id=?", (identity,)
            ).fetchone()
            conn.execute(
                "UPDATE model_requests SET disposition=? WHERE id=? AND disposition='returned'",
                (reason, identity),
            )
            if row and row[0]:
                conn.execute(
                    "UPDATE specialist_tasks SET state=? WHERE id=? AND state='planning'",
                    (reason, row[0]),
                )


class Observation:
    def __init__(self, telemetry, context):
        self.telemetry, self.context = telemetry, context
        self.identity = None
        self.tokens = None

    def start(self, model, provider, input_chars):
        t, c = self.telemetry, self.context
        self.identity = uuid.uuid4().hex
        self.started = time.monotonic()
        now = time.time()
        with t.db() as conn:
            conn.execute(
                "INSERT INTO model_requests VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    self.identity,
                    c["channel"],
                    c["account"],
                    c["principal"],
                    c["parent"],
                    c["agent"],
                    c["revision"],
                    c["epoch"],
                    c["step"],
                    c["child"],
                    str(model),
                    str(provider),
                    c["source"],
                    "started",
                    "pending",
                    now,
                    None,
                    input_chars,
                    None,
                    None,
                    None,
                    None,
                    None,
                ),
            )
            if (
                c["request"]
                and conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='specialist_tasks'"
                ).fetchone()
            ):
                p = c["request"]
                conn.execute(
                    "INSERT INTO specialist_tasks VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET model_calls=model_calls+1,updated=excluded.updated",
                    (
                        c["child"],
                        c["channel"],
                        c["account"],
                        c["principal"],
                        c["parent"],
                        c["agent"],
                        c["revision"],
                        c["epoch"],
                        "planning",
                        p["goal"],
                        json.dumps(p["material_refs"]),
                        "{}",
                        "{}",
                        1,
                        now,
                        now,
                    ),
                )
        return self.identity

    def finish(self, state, usage=None, error_type=""):
        if not self.identity:
            return
        usage = usage if isinstance(usage, dict) else {}

        def count(*names):
            value = next((usage[n] for n in names if n in usage), None)
            return (
                value
                if isinstance(value, int) and not isinstance(value, bool) and value >= 0
                else None
            )

        self.tokens = count("total_tokens")
        if self.tokens is None:
            prompt = count("prompt_tokens", "input_tokens")
            completion = count("completion_tokens", "output_tokens")
            if prompt is not None and completion is not None:
                self.tokens = prompt + completion
        cached = (
            usage.get("prompt_tokens_details", {}).get("cached_tokens")
            if isinstance(usage.get("prompt_tokens_details"), dict)
            else usage.get("prompt_cache_hit_tokens")
        )
        with self.telemetry.db() as conn:
            conn.execute(
                "UPDATE model_requests SET state=?,disposition=?,duration_ms=?,prompt_tokens=?,completion_tokens=?,total_tokens=?,cached_tokens=?,error_type=? WHERE id=?",
                (
                    state,
                    "returned" if state == "completed" else "rejected",
                    round((time.monotonic() - self.started) * 1000, 3),
                    count("prompt_tokens", "input_tokens"),
                    count("completion_tokens", "output_tokens"),
                    count("total_tokens"),
                    cached
                    if isinstance(cached, int) and not isinstance(cached, bool) and cached >= 0
                    else None,
                    error_type,
                    self.identity,
                ),
            )
            if state != "completed" and self.context["child"]:
                conn.execute(
                    "UPDATE specialist_tasks SET state='failed' WHERE id=? AND state='planning'",
                    (self.context["child"],),
                )
