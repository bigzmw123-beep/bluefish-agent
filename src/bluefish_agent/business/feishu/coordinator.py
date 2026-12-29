"""Compatibility entry point. New composition uses FeishuSupervisor directly."""

from .orchestration import FeishuSupervisor


class FeishuCoordinator(FeishuSupervisor):
    pass
