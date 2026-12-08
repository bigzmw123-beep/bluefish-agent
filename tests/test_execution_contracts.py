import ast,inspect,tempfile,unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
from bluefish_agent.assistant import JobStore
from bluefish_agent.shared_sessions import SharedWorker,Conversations
from bluefish_agent.execution_protocol import ExecutionRequest
from bluefish_agent.task_delivery import TaskDelivery,ComputerExecutor
from test_shared_sessions import FakeChannel

class ExecutionContracts(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.store=JobStore(self.root/'data');self.convs=Conversations(self.store,self.root/'work');self.channel=FakeChannel();self.worker=SharedWorker(self.store,self.channel,self.convs)
        helper=patch('bluefish_agent.shared_sessions.prepare_workspace',new=AsyncMock());helper.start();self.addCleanup(helper.stop)
    async def test_executor_returns_result_application_controls_acceptance(self):
        j=self.store.create('owner','r','调研一个主题',kind='task',conversation_id=self.convs.active('owner')['id']);claimed=self.store.claim();delivery=TaskDelivery(self.store,self.root/'work');request=await delivery.request(claimed)
        await self.worker.run_job(claimed,kind_override='task',execution=request)
        self.assertEqual(request.result.state,'completed');self.assertEqual(self.store.get(j['id'],'owner')['state'],'running')
        delivery.accept(claimed,request.result);self.assertEqual(self.store.get(j['id'],'owner')['state'],'partial')
    async def test_alternate_executor_uses_same_data_protocol(self):
        j=self.store.create('owner','a','task');claimed=self.store.claim();store=self.store
        class Delivery:
            async def request(self,job):return ExecutionRequest('execute this')
            def accept(self,job,result):store.finish(job['id'],result.state,result.summary)
        class OtherExecutor:
            async def run_job(self,job,kind_override,execution):
                from bluefish_agent.execution_protocol import ExecutionResult
                execution.result=ExecutionResult('completed','alternate executor')
        await ComputerExecutor(OtherExecutor(),Delivery()).run_job(claimed)
        self.assertEqual(self.store.get(j['id'],'owner')['summary'],'alternate executor')
    def test_dsh_transport_has_no_workflow_or_release_dependencies(self):
        source=inspect.getsource(SharedWorker)
        self.assertNotIn('Workflows',source);self.assertNotIn('assemble(',source);self.assertNotIn('assess(',source);self.assertNotIn('GitHub',source)
        self.assertNotIn('self.store.claim(',source)
    async def test_unstructured_task_rejected_before_channel_open(self):
        self.store.create('owner','raw','task')
        with self.assertRaises(ValueError):await self.worker.run_job(self.store.claim())
        self.assertEqual(self.channel.sent,[]);self.assertIsNone(self.channel.workspace)
