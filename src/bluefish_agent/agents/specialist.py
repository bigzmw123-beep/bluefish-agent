"""Independent specialist decisions; only the supervisor can hand off work."""

from dataclasses import dataclass
from ..capabilities import REGISTRY


@dataclass(frozen=True)
class Specialist:
    name: str
    prompt: str

    @property
    def actions(self):
        return REGISTRY.allowed(self.name) - {"delegate"}

    def decide(self, model, packet, allowed_actions=None):
        allowed = (
            self.actions | {"delegate"} if allowed_actions is None else frozenset(allowed_actions)
        )
        if not allowed <= self.actions | {"delegate"}:
            raise ValueError("channel cannot expand specialist capabilities")
        packet = {**packet, "allowed_actions": sorted(allowed)}
        result = model(self.prompt, packet, allowed)
        if result.get("action") not in allowed:
            raise ValueError("specialist requested an unavailable capability")
        return result
