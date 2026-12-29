"""Cooperative, non-blocking leases. OS locks expire when the owning process dies."""

from contextlib import ExitStack, contextmanager
import errno
import hashlib
import json
from pathlib import Path
import time

from ..runtime.locking import service_lock


def _take(stack, path):
    try:
        stack.enter_context(service_lock(path))
    except OSError as exc:
        if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
            raise
        return False
    return True


def live(store, key):
    path = store.directory / "leases" / (key + ".lock")
    with ExitStack() as stack:
        return path.exists() and not _take(stack, path)


class Scheduler:
    def __init__(self, store, classify, shared=None):
        self.store = store
        self.classify = classify
        self.active = {}
        self.local = store.directory / "leases"
        self.shared = Path(shared) if shared else self.local
        for directory in (self.local, self.shared):
            directory.mkdir(parents=True, exist_ok=True)

    def select(self, job, lane):
        reservation = self.active.get(job)
        if reservation:
            if lane not in reservation.lanes:
                raise RuntimeError("任务路由已改变，未取得所需执行位")
            for other, stack in reservation.slots.items():
                if other != lane:
                    stack.close()

    @contextmanager
    def lease(self):
        with ExitStack() as stack:
            yield Reservation(self, stack)


class Reservation:
    def __init__(self, scheduler, stack):
        self.scheduler = scheduler
        self.stack = stack
        self.blocked = set()
        self.busy = set()

    def owns(self, key):
        return live(self.scheduler.store, key)

    def acquire(self, row, spec):
        # Called inside the store's claim transaction. No model calls or waits here.
        local, shared = self.scheduler.local, self.scheduler.shared
        keys = [
            hashlib.sha256(json.dumps([row["scope"], kind, spec[kind]]).encode()).hexdigest()
            for kind in ("project_id", "conversation_id", "parent_id")
            if spec.get(kind)
        ]
        if self.blocked.intersection(keys):
            return False
        if len(self.busy) == 2:
            return False
        lanes = self.scheduler.classify(row, spec)
        self.blocked.update(keys)
        if self.busy.intersection(lanes):
            return False
        with ExitStack() as candidate:
            if any(not _take(candidate, local / (key + ".lock")) for key in keys):
                return False
            slots = {}
            for lane in lanes:
                slots[lane] = candidate.enter_context(ExitStack())
                count = {"desktop": 1, "isolated": 2}[lane]
                if not any(_take(slots[lane], shared / f"{lane}-{i}.lock") for i in range(count)):
                    self.busy.add(lane)
                    return False
            if not _take(candidate, local / (row["id"] + ".lock")):
                return False
            self.stack.enter_context(candidate.pop_all())
            self.lanes = lanes
            self.slots = slots
            self.scheduler.active[row["id"]] = self
            self.stack.callback(self.scheduler.active.pop, row["id"])
            return True

    def summary(self, job):
        return json.dumps(
            {"lanes": self.lanes, "queue_ms": max(0, round((time.time() - job["created"]) * 1000))}
        )
