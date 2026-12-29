"""Immutable workflow budgets. Credentials and user permissions never live here."""

from dataclasses import dataclass


@dataclass(frozen=True)
class WorkflowLimits:
    search_steps: int = 12
    repeated_tool_calls: int = 2
    discovery_queries: int = 4
    discovery_cards: int = 5
    discovery_actions: int = 8
    catalog_poll_seconds: int = 5
    catalog_refresh_seconds: int = 60
    catalog_query_cache_seconds: int = 30
    catalog_query_pages: int = 6


DEFAULT_LIMITS = WorkflowLimits()
