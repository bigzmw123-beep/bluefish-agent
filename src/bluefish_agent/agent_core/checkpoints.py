"""SQLite snapshots. Only idle, validated boundaries are eligible for automatic requeue."""

import hashlib
import json
import time
import uuid

from .jobs import CHECKPOINTS, transition


def encode(value):
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    ).encode()


def checksum(job, scope, channel, data):
    return hashlib.sha256(encode([job, scope, channel, data])).hexdigest()


def unpack(row, scope, channel):
    if (
        row["scope"] != scope
        or row["channel"] != channel
        or checksum(row["job"], scope, channel, row["data"]) != row["digest"]
    ):
        raise ValueError("工程检查点身份或内容校验失败")
    return json.loads(row["data"])


def initialize(db):
    for route in CHECKPOINTS.values():
        db.execute(f"""CREATE TABLE IF NOT EXISTS {route.checkpoint_table}(
        job TEXT PRIMARY KEY,scope TEXT NOT NULL,channel TEXT NOT NULL,lease TEXT NOT NULL,
        busy INTEGER NOT NULL,data TEXT NOT NULL,digest TEXT NOT NULL)""")


def engine_for(db, key):
    found = [
        k
        for k, v in CHECKPOINTS.items()
        if db.execute(f"SELECT 1 FROM {v.checkpoint_table} WHERE job=?", (key,)).fetchone()
    ]
    if len(found) > 1:
        raise ValueError("任务存在冲突的执行检查点")
    return found[0] if found else None


def recover(db, job):
    try:
        engine = engine_for(db, job)
        if not engine:
            return False
        route = CHECKPOINTS[engine]
        row = db.execute(
            f"SELECT * FROM {route.checkpoint_table} WHERE job=? AND busy=0", (job,)
        ).fetchone()
        if not row:
            return False
        saved = db.execute("SELECT data FROM task_context WHERE job=?", (job,)).fetchone()
        if not saved:
            return False
        spec = json.loads(saved[0])
        if not isinstance(spec, dict) or spec.get("kind") == "chat":
            return False
        data = unpack(row, row["scope"], row["channel"])
        if (
            not isinstance(data, dict)
            or data.get("stage") not in route.stages
            or data.get("blocked")
        ):
            return False
    except (TypeError, ValueError, RecursionError):
        return False
    state = transition("running", "queued", checkpoint=True)
    changed = db.execute(
        "UPDATE jobs SET state=?,progress='等待从检查点恢复',updated=? WHERE id=? AND scope=? AND state='running' AND cancel=0",
        (state, time.time(), job, row["scope"]),
    ).rowcount
    if changed:
        db.execute(f"UPDATE {route.checkpoint_table} SET lease='' WHERE job=?", (job,))
    return bool(changed)


class Checkpoint:
    def __init__(self, store, job, channel, engine):
        self.engine = engine
        self.table = CHECKPOINTS[engine].checkpoint_table
        self.store, self.job, self.scope, self.channel = store, job["id"], job["scope"], channel
        self.lease = uuid.uuid4().hex

    def exists(self):
        with self.store.db() as db:
            return (
                db.execute(f"SELECT 1 FROM {self.table} WHERE job=?", (self.job,)).fetchone()
                is not None
            )

    def acquire(self, initial):
        with self.store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(
                "SELECT 1 FROM jobs WHERE id=? AND scope=? AND state='running' AND cancel=0",
                (self.job, self.scope),
            ).fetchone():
                return None
            if engine_for(db, self.job) not in (None, self.engine):
                raise ValueError("执行路径与检查点不符")
            existing = db.execute(f"SELECT * FROM {self.table} WHERE job=?", (self.job,)).fetchone()
            if existing:
                if existing["lease"] or existing["busy"]:
                    return None
                state = unpack(existing, self.scope, self.channel)
                db.execute(f"UPDATE {self.table} SET lease=? WHERE job=?", (self.lease, self.job))
                return state
            if initial is None:
                raise ValueError("检查点丢失")
            data = encode(initial).decode()
            db.execute(
                f"INSERT INTO {self.table}(job,scope,channel,lease,busy,data,digest) VALUES(?,?,?,?,0,?,?)",
                (
                    self.job,
                    self.scope,
                    self.channel,
                    self.lease,
                    data,
                    checksum(self.job, self.scope, self.channel, data),
                ),
            )
            return initial

    def save(self, state, busy=False):
        if state["stage"] not in CHECKPOINTS[self.engine].stages:
            raise ValueError("无效检查点阶段")
        data = encode(state).decode()
        with self.store.db() as db:
            changed = db.execute(
                f"""UPDATE {self.table} SET busy=?,data=?,digest=?
              WHERE job=? AND lease=? AND EXISTS(SELECT 1 FROM jobs WHERE id=? AND state='running' AND cancel=0)""",
                (
                    int(busy),
                    data,
                    checksum(self.job, self.scope, self.channel, data),
                    self.job,
                    self.lease,
                    self.job,
                ),
            ).rowcount
            if not changed:
                raise RuntimeError("工程已停止或执行权已转移")
            if not busy:
                record = json.dumps(
                    {
                        "stage": state["stage"],
                        "files": len(state.get("files", state.get("changes", {}))),
                        "runs": state.get("runs", 0),
                        "passed": state.get("passed", 0),
                    }
                )
                db.execute(
                    "INSERT INTO task_timeline(job,kind,text,created) VALUES(?,?,?,?)",
                    (self.job, self.engine + "_checkpoint", record, time.time()),
                )
