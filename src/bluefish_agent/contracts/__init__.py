"""Channel-independent delegation contracts."""

from dataclasses import dataclass


@dataclass(frozen=True)
class TaskScope:
    channel: str
    account: str
    principal: str
    task: str

    def __post_init__(self):
        if not all((self.channel, self.account, self.principal, self.task)):
            raise ValueError("delegation requires a complete task scope")


@dataclass(frozen=True)
class AgentRequest:
    scope: TaskScope
    agent: str
    goal: str
    revision: int
    step: int
    allowed_actions: tuple[str, ...]
    material_refs: tuple[str, ...] = ()
    max_steps: int = 12
    epoch: int = 0

    def __post_init__(self):
        if (
            not self.goal
            or not self.agent
            or not self.allowed_actions
            or not 1 <= self.max_steps <= 64
            or self.revision < 0
            or self.epoch < 0
            or not 0 <= self.step <= self.max_steps
        ):
            raise ValueError("invalid delegation goal or budget")


@dataclass(frozen=True)
class AgentResult:
    status: str
    summary: str
    parent_state: str
    references: tuple[str, ...] = ()

    def __post_init__(self):
        if self.status not in ("completed", "waiting_external", "needs_clarification", "failed"):
            raise ValueError("invalid specialist result")


def delegation(
    scope, agent, goal, *, revision=0, step=0, material_refs=(), epoch=0, group=False, max_steps=64
):
    from ..capabilities import REGISTRY

    return AgentRequest(
        scope,
        agent,
        goal,
        revision,
        step,
        tuple(sorted(REGISTRY.allowed(agent, scope.channel, group=group))),
        tuple(material_refs),
        max_steps,
        epoch,
    )
