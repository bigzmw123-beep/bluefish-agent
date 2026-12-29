"""DSH-independent execution specialist. Workflow acceptance stays outside transport."""

from ...contracts import AgentRequest, TaskScope
from ...supervisor.runtime import DelegationRuntime


class ExecutionRunner:
    def __init__(self, worker, delivery=None, *, channel="computer"):
        if delivery is None:
            from ...task_delivery import TaskDelivery

            delivery = TaskDelivery(worker.store, worker.workspaces, worker.context_provider)
        self.worker, self.delivery = worker, delivery
        self.channel = channel
        self.store = getattr(worker, "store", None) or getattr(delivery, "store", None)
        self.runs = DelegationRuntime(self.store.db) if self.store else None

    async def run_job(self, job):
        async def execute():
            from ...supervisor.graph import PlanStopped

            try:
                request = await self.delivery.request(job)
            except PlanStopped:
                self.store.finish(job["id"], "cancelled")
                return
            if self.store and self.store.get(job["id"], job["scope"])["cancel"]:
                self.store.finish(job["id"], "cancelled")
                return
            await self.worker.run_job(job, kind_override="task", execution=request)
            if request.result is None:
                raise RuntimeError("执行器未返回执行结果")
            self.delivery.accept(job, request.result)

        if self.runs is None:
            # Dependency-injected transports can be tested without a persistent store.
            await execute()
            return
        request = AgentRequest(
            TaskScope(self.channel, job["scope"], job["scope"], job["id"]),
            "execution",
            job["task"],
            0,
            0,
            ("computer",),
        )
        await self.runs.execute_async(
            request,
            {"action": "computer"},
            execute,
            lambda: self.store.get(job["id"], job["scope"])["state"],
        )

    async def stop(self):
        await self.worker.stop()
