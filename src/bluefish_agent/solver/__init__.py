"""Local tools backed by the configured model. No account or channel tools exposed."""

from .container_policy import installed
from .routing import RoutedExecutor
from .runtime import Solver
from .transport import chooser


def builtin_tools():
    from . import files, sandbox, tables

    return [*files.tools(), *tables.tools(), *sandbox.tools()]


def http_executor(store, workspaces, provider, model, channel="local"):
    return Solver(
        store,
        workspaces,
        chooser(provider, model),
        builtin_tools,
        channel=channel,
        docker=installed(channel),
        independent_review=True,
        adaptive=True,
        secrets=(provider["api_key"],),
    )


def install(core, workspaces, provider, model, channel, *, attached=None):
    solver = http_executor(core.store, workspaces, provider, model, channel)
    router = RoutedExecutor(core.store, core.executors["dsh_desktop"], solver, attached)
    core.register("computer", router)
    from pathlib import Path
    from ..agent_core.scheduling import Scheduler

    shared = Path.home() / ".bluefish" / "slots" if channel in {"qq", "feishu", "local"} else None
    core.scheduler = Scheduler(core.store, router.lanes, shared)
    router.scheduler = core.scheduler
    core.parallelism = 3
    core.default_executor = "computer"
    return router
