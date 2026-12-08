"""Workflow selection and acceptance belong to the application, never to DSH."""
import json
from .computer_workflows import Workflows
from .execution_context import assemble
from .execution_protocol import ExecutionRequest
from .task_context import context,assess

class TaskDelivery:
    def __init__(self,store,workspaces,context_provider=None):
        self.store=store;self.workspaces=workspaces;self.context_provider=context_provider;self.workflows=Workflows(store)
    async def request(self,job):
        spec=context(self.store,job['id']);workflow=self.workflows.prepare(job)
        brief=await self.context_provider(job) if self.context_provider else ''
        parent='父任务和实际文件位置见 requests/'+job['id']+'-parent.md，按需读取。' if spec.get('parent_id') else ''
        packet=assemble(job['task'],brief,parent,'outputs/'+job['id'],spec.get('acceptance',[]),self.workflows.prompt(workflow))
        self.store.trace(job['id'],'context_budget',json.dumps({k:v for k,v in packet.items() if k!='text'},ensure_ascii=False))
        priority=tuple(workflow['data'].get('contract',{}).get('files',[])) if workflow else ()
        return ExecutionRequest(packet['text'],priority)
    def accept(self,job,result):
        if result.state=='completed':
            spec=context(self.store,job['id']);snapshot=self.workspaces/job['id']
            assessment=assess(snapshot,result.artifacts,result.receipt,spec.get('acceptance',[]))
            self.store.trace(job['id'],'acceptance',json.dumps(assessment,ensure_ascii=False))
            workflow=self.workflows.get(job['id'],job['scope'])
            checks=self.workflows.evaluate(workflow,snapshot/'outputs') if workflow else []
            if checks:self.store.trace(job['id'],'workflow_contract',json.dumps(checks,ensure_ascii=False))
            if not assessment['file_checks_passed'] or assessment['task_incomplete'] or any(not c['passed'] for c in checks):result.state='partial'
        self.store.finish(job['id'],result.state,result.summary,error=result.error,artifacts=result.artifacts)

class ComputerExecutor:
    """Application orchestration around an injected execution transport."""
    def __init__(self,worker,delivery=None):
        self.worker=worker
        self.delivery=delivery if delivery is not None else TaskDelivery(worker.store,worker.workspaces,worker.context_provider)
    async def run_job(self,job):
        request=await self.delivery.request(job)
        await self.worker.run_job(job,kind_override='task',execution=request)
        if request.result is None:raise RuntimeError('执行器未返回执行结果')
        self.delivery.accept(job,request.result)
    async def stop(self):await self.worker.stop()
