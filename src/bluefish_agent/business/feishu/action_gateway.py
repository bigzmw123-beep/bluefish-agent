"""Explicit platform capabilities. No arbitrary API or agent-to-agent calls."""

from types import SimpleNamespace
from ...capabilities import REGISTRY
from . import research_actions, collaboration_actions, execution_actions, platform_actions


def execute(owner, account, task, data, action):
    kind = action["action"]
    binding = REGISTRY.get(kind).binding
    if binding == "research":
        module = research_actions
        names = (
            "tools",
            "limits",
            "defer_responsibility",
            "clarify",
            "save",
            "wait_permission",
            "report_blocked",
        )
    elif binding == "execution":
        module = execution_actions
        names = (
            "tools",
            "clarify",
            "verified_documents",
            "delivery_permissions",
            "execution_materials",
            "save",
            "delegate",
        )
    elif binding == "collaboration":
        module = collaboration_actions
        names = (
            "tools",
            "clarify",
            "defer_responsibility",
            "colleague_inquiry",
            "document_delivery",
            "execution_materials",
        )
    elif binding == "platform":
        module = platform_actions
        names = ("tools", "clarify", "wait_permission", "report_blocked", "inbox", "save")
    else:
        raise ValueError("unregistered platform capability")
    context = SimpleNamespace(**{name: getattr(owner, name) for name in names})
    return module.execute(context, account, task, data, action)
