"""Shared task engine composition. Channel policy and data roots are arguments."""

from pathlib import Path
from ..assistant import JobStore, DshWorker
from ..assistant_core import AssistantCore
from ..shared_sessions import Conversations


def create_task_core(directory, workspaces, command, environment, overlay, profile, secrets=()):
    directory, workspaces = Path(directory), Path(workspaces)
    store = JobStore(directory)
    store.recover()
    core = AssistantCore(store, Conversations(store, workspaces))
    worker = DshWorker(
        store,
        command,
        environment,
        workspaces,
        overlay,
        600,
        secrets,
        task_preamble=profile.execution_preamble,
    )
    core.register("dsh_desktop", worker)
    return core
