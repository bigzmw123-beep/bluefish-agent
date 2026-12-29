"""Shared computer job states, transitions and execution resource policy.

A channel may own additional waiting states. A completed job makes no claim
about whether a channel has delivered the result.
"""

from dataclasses import dataclass

TERMINAL_LABELS = {
    "handed_off": "已交给DSH桌面",
    "partial": "任务部分完成",
    "needs_clarification": "待补充信息",
    "completed": "任务完成",
    "failed": "任务未完成",
    "cancelled": "任务已取消",
    "interrupted": "任务被中断",
}
TERMINAL = frozenset(TERMINAL_LABELS)
RESULTS = frozenset({"completed", "partial"})
ACTIVE = frozenset({"queued", "running", "cancelling"})
TRANSITIONS = {
    "queued": {"running", "cancelled"},
    "running": TERMINAL | {"cancelling"},
    "cancelling": {"cancelled", "interrupted"},
}


def transition(state, target, *, checkpoint=False):
    if checkpoint and (state, target) == ("running", "queued"):
        return target
    if target not in TRANSITIONS.get(state, ()):
        raise ValueError("当前任务状态不允许此操作")
    return target


def cancellation(state):
    if state in TERMINAL or state == "cancelling":
        return state
    return transition(state, "cancelled" if state == "queued" else "cancelling")


@dataclass(frozen=True)
class Route:
    lanes: tuple[str, ...]
    checkpoint_table: str = ""
    stages: tuple[str, ...] = ()


ROUTES = {
    "dsh": Route(("desktop",)),
    "review": Route(("desktop", "isolated")),
    "solver": Route(("isolated",)),
    "collaboration": Route(
        ("isolated",), "collaboration_runs", ("plan", "execute", "review", "verified")
    ),
    "project": Route(
        ("isolated",),
        "project_runs",
        ("plan", "review", "write", "test", "replan", "repair", "verified"),
    ),
    "repository": Route(
        ("isolated",), "repository_runs", ("baseline", "propose", "test", "verified")
    ),
}
CHECKPOINTS = {name: r for name, r in ROUTES.items() if r.checkpoint_table}
