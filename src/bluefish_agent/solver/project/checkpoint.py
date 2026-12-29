"""Project-specific continuation policy over the shared checkpoint journal."""

from ...agent_core.checkpoints import Checkpoint, checksum, recover, unpack

__all__ = ["Journal", "checksum", "recover", "unpack"]


class Journal(Checkpoint):
    def __init__(self, store, job, channel):
        super().__init__(store, job, channel, "project")

    def parent(self, key, project):
        from ...task_context import context

        parent = self.store.get(key, self.scope)
        if (
            parent["state"] not in {"failed", "interrupted"}
            or context(self.store, key).get("project_id", "") != project
        ):
            raise ValueError("只可续办本项目已失败或中断的工程任务")
        with self.store.db() as db:
            row = db.execute("SELECT * FROM project_runs WHERE job=?", (key,)).fetchone()
        if not row:
            raise ValueError("未找到可用工程检查点")
        state = unpack(row, self.scope, self.channel)
        if state.get("blocked"):
            raise ValueError("上次清理结果未知，需先人工核对")
        return state
