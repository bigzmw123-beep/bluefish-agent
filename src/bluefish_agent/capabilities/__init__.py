"""Single source for role capabilities, bindings and recovery policies."""

from dataclasses import dataclass
from enum import Enum


class Recovery(str, Enum):
    READ = "read"
    JOURNALED = "journaled"
    REVIEW = "review"


@dataclass(frozen=True)
class Capability:
    name: str
    roles: tuple[str, ...]
    binding: str
    recovery: Recovery
    group: bool = False
    channels: tuple[str, ...] = ("feishu",)
    review_channels: tuple[str, ...] = ()

    def recovery_for(self, channel):
        return Recovery.REVIEW if channel in self.review_channels else self.recovery


class CapabilityRegistry:
    def __init__(self, capabilities):
        self._items = {item.name: item for item in capabilities}
        if len(self._items) != len(capabilities):
            raise ValueError("duplicate capability")

    def get(self, name):
        if name not in self._items:
            raise ValueError("unregistered capability: " + str(name))
        return self._items[name]

    def allowed(self, role, channel="feishu", *, group=False):
        return frozenset(
            c.name
            for c in self._items.values()
            if role in c.roles and channel in c.channels and (not group or c.group)
        )

    def roles(self):
        return frozenset(role for c in self._items.values() for role in c.roles)

    def names(self, channel="feishu"):
        return frozenset(c.name for c in self._items.values() if channel in c.channels)

    def owner(self, name, preferred=None):
        roles = self.get(name).roles
        return preferred if preferred in roles else roles[0]

    def agent_enabled(self, role, channel, group=False):
        return bool(self.allowed(role, channel, group=group) - {"clarify", "delegate"})


REGISTRY = CapabilityRegistry(
    [
        *[
            Capability(name, ("research",), "research", Recovery.READ)
            for name in (
                "search_local",
                "search_docs",
                "search_messages",
                "read_doc",
                "read_blocks",
            )
        ],
        *[
            Capability(name, ("collaboration",), "research", Recovery.READ)
            for name in ("search_cards", "read_card")
        ],
        *[
            Capability(name, ("research",), "research", Recovery.READ, True)
            for name in ("group_announcement", "group_files")
        ],
        Capability("group_file_input", ("research",), "research", Recovery.JOURNALED, True),
        Capability("edit_block", ("research",), "platform", Recovery.JOURNALED),
        Capability("finish_group", ("research",), "platform", Recovery.JOURNALED, True),
        Capability("finish", ("research",), "collaboration", Recovery.JOURNALED),
        Capability("ask", ("collaboration",), "collaboration", Recovery.JOURNALED),
        Capability(
            "computer",
            ("execution",),
            "execution",
            Recovery.JOURNALED,
            True,
            ("feishu", "qq", "computer"),
            ("qq", "computer"),
        ),
        Capability(
            "clarify",
            ("research", "collaboration", "execution"),
            "collaboration",
            Recovery.JOURNALED,
            True,
        ),
        Capability(
            "delegate",
            ("research", "collaboration", "execution"),
            "supervisor",
            Recovery.READ,
            True,
        ),
    ]
)
