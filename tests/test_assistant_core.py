import tempfile,unittest
from pathlib import Path
from bluefish_agent.assistant import JobStore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.task_context import context


class FakeExecutor:
    def __init__(self,store,fail=False):self.store=store;self.calls=[];self.fail=fail
    async def run_job(self,job):
        self.calls.append(job['id'])
        if self.fail:raise OSError('unknown outcome')
        self.store.finish(job['id'],'completed','done')
    async def stop(self):pass


class CoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=JobStore(Path(self.temp.name)/'data')
        self.convs=Conversations(self.store,Path(self.temp.name)/'work')
        self.core=AssistantCore(self.store,self.convs)
        self.fake=FakeExecutor(self.store);self.core.register('dsh_desktop',self.fake)

    async def test_retry_pins_context_after_session_switch_and_restart(self):
        job=self.core.submit('owner','native-1','hello',kind='chat')
        pinned=context(self.store,job['id'])['conversation_id']
        self.convs.new('owner')
        core=AssistantCore(self.store,self.convs);core.register('dsh_desktop',self.fake)
        same=core.submit('owner','native-1','hello',kind='chat')
        self.assertEqual(job['id'],same['id'])
        self.assertEqual(context(self.store,same['id'])['conversation_id'],pinned)
        await core.run_once();await core.run_once()
        self.assertEqual(self.fake.calls,[job['id']])
        with self.assertRaises(ValueError):core.submit('owner','native-1','changed',kind='chat')

    async def test_executor_extension_and_unknown_outcome_no_fallback(self):
        other=FakeExecutor(self.store,True);self.core.register('other',other)
        job=self.core.submit('owner','1','task',executor='other')
        await self.core.run_once();await self.core.run_once()
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'interrupted')
        self.assertEqual(other.calls,[job['id']]);self.assertEqual(self.fake.calls,[])

    async def test_missing_executor_after_restart_never_falls_back(self):
        self.core.register('other',self.fake)
        job=self.core.submit('owner','1','task',executor='other')
        self.core.executors.pop('other');await self.core.run_once()
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'failed')
        self.assertEqual(self.fake.calls,[])

    async def test_scope_and_parent_isolation(self):
        parent=self.core.submit('owner','1','task');await self.core.run_once()
        with self.assertRaises(ValueError):self.core.submit('other','2','task',parent_id=parent['id'])
        with self.assertRaises(ValueError):self.core.submit('other','3','task',conversation_id=context(self.store,parent['id'])['conversation_id'])
        child=self.core.submit('owner','4','continue',parent_id=parent['id'])
        self.assertEqual(context(self.store,parent['id'])['conversation_id'],context(self.store,child['id'])['conversation_id'])

    async def test_invalid_request_and_cancel_before_dispatch(self):
        with self.assertRaises(ValueError):self.core.submit('','1','task')
        with self.assertRaises(ValueError):self.core.submit('owner','1','task',executor='missing')
        self.assertEqual(self.store.list(),[])
        job=self.core.submit('owner','2','task');self.store.cancel(job['id'],'owner')
        self.assertFalse(await self.core.run_once());self.assertEqual(self.fake.calls,[])
