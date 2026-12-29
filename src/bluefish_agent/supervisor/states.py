"""Explicit state projection. Unknown states never mean success."""

ACTIVE = frozenset(("searching", "resuming", "acting", "queued", "running"))
WAITING = frozenset(("waiting", "waiting_permission", "needs_sharing", "delegated"))
FAILED = frozenset(
    ("needs_attention", "cancelled", "failed", "partial", "interrupted", "reply_failed")
)
KNOWN = ACTIVE | WAITING | FAILED | {"completed", "needs_clarification", "handed_off"}


def result_status(parent_state):
    if parent_state not in KNOWN:
        raise ValueError("unknown parent state: " + str(parent_state))
    if parent_state in WAITING or parent_state == "handed_off":
        return "waiting_external"
    if parent_state == "needs_clarification":
        return "needs_clarification"
    return "failed" if parent_state in FAILED else "completed"


def task_phase(parent_state, action, role):
    status = result_status(parent_state)
    if (
        action == "delegate"
        or parent_state == "completed"
        or (parent_state == "delegated" and role != "execution")
    ):
        return "completed"
    return "active" if parent_state in ACTIVE else status
