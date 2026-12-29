"""Business is injected into infrastructure, never selected by channel branches."""

from dataclasses import dataclass


@dataclass(frozen=True)
class BusinessProfile:
    name: str
    memory_namespace: str
    execution_preamble: str

    def scope(self, user, peer):
        if not self.name or not user or not peer:
            raise ValueError("channel, user and peer are required")
        return ":".join((self.name, user, peer))
