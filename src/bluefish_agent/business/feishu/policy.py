"""Feishu collaboration policy, deliberately independent of QQ persona."""

from ...agent_core.contracts import BusinessProfile

from ...capabilities import REGISTRY

ACTIONS = REGISTRY.names() - {"delegate"}

STATES = frozenset(
    (
        "searching",
        "acting",
        "waiting",
        "waiting_permission",
        "resuming",
        "completed",
        "cancelled",
        "needs_clarification",
        "needs_sharing",
        "needs_attention",
        "delegated",
    )
)
PROFILE = BusinessProfile(
    name="feishu",
    memory_namespace="feishu-personal",
    execution_preamble="你在处理飞书个人助理委派的电脑任务。仅依据本次目标和必要资料执行；回复简洁准确，不使用QQ人设或私人记忆。",
)
