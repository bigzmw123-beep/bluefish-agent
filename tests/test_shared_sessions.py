import asyncio,json,tempfile,unittest
from pathlib import Path
from unittest.mock import AsyncMock,patch
from bluefish_agent.assistant import JobStore
from bluefish_agent.shared_sessions import Conversations,SharedWorker,BridgeError,DesktopChannel
from bluefish_agent.channel import message_kind,original_message,PREFIX
from bluefish_agent.memory_gateway import dispatch

class RegistryTests(unittest.TestCase):
    def setUp(self):self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=JobStore(self.root/'data');self.registry=Conversations(self.store,self.root/'work')
    def tearDown(self):self.temp.cleanup()
    def test_default_is_persistent_and_scoped(self):
        a=self.registry.active('a');self.assertEqual(a['id'],Conversations(JobStore(self.root/'data'),self.root/'work').active('a')['id'])
        b=self.registry.active('b');self.assertNotEqual(a['id'],b['id'])
        with self.assertRaises(ValueError):self.registry.get(a['id'],'b')
        with self.assertRaises(ValueError):self.store.create('b','request','test',conversation_id=a['id'])
    def test_select_does_not_replace_history(self):
        a=self.registry.active('a');b=self.registry.new('a');self.assertEqual(self.registry.active('a')['id'],b['id']);self.registry.select(a['id'],'a')
        self.assertEqual(self.registry.active('a')['id'],a['id']);self.assertEqual(len(self.registry.list('a')),2)
        self.registry.select(b['id'],'a',activity_time=1)
        self.assertEqual(self.registry.active('a')['id'],a['id'])
    def test_channel_envelope_preserves_literal_user_text(self):
        self.assertEqual(original_message({'processed_plain_text':PREFIX+'原文：你好'})['processed_plain_text'],'原文：你好')
        self.assertEqual(message_kind('你在干嘛'),'chat');self.assertEqual(message_kind('帮我生成Markdown文件'),'task')
    def test_memory_proxy_denies_scope_and_identity_override(self):
        from types import SimpleNamespace
        plugin=SimpleNamespace(owner_scope=AsyncMock(return_value='a'),search=AsyncMock(return_value={'success':True}),ctx=SimpleNamespace(paths=SimpleNamespace(data_dir=self.root/'plugins/memory')))
        self.assertFalse(asyncio.run(dispatch(plugin,'bluefish_memory_search',{'query':'test'},'b'))['success'])
        with self.assertRaises(ValueError):asyncio.run(dispatch(plugin,'bluefish_memory_search',{'query':'test','stream_id':'b'},'a'))
        self.assertTrue(asyncio.run(dispatch(plugin,'bluefish_memory_search',{'query':'test'},'a'))['success'])
    def test_memory_proxy_does_not_attach_assistant_project_storage(self):
        from types import SimpleNamespace
        receipt={'success':True,'records':[{'text':'provider result'}]}
        plugin=SimpleNamespace(owner_scope=AsyncMock(return_value='a'),search=AsyncMock(return_value=receipt))
        self.assertEqual(asyncio.run(dispatch(plugin,'bluefish_memory_search',{'query':'test'},'a')),receipt)
    def test_missing_desktop_credentials_fail_closed(self):
        client=DesktopChannel({'url':'http://127.0.0.1:8772/v1/channel','token_file':str(self.root/'missing')})
        with self.assertRaises(BridgeError):asyncio.run(client.call(action='health'))
        client=DesktopChannel({'url':'https://example.invalid/','token_file':str(self.root/'missing')})
        with self.assertRaises(BridgeError):asyncio.run(client.call(action='health'))

    def test_verification_payloads_are_bounded_and_missing_proof_rejected(self):
        from bluefish_agent.task_context import verification_text
        for value in ('Read file',{'method':'Read file'},['Read file']):self.assertTrue(verification_text({'verification':value}))
        for value in ('',{},[],True,1,{'blob':'x'*8001}):self.assertEqual(verification_text({'verification':value}),'')

class FakeChannel:
    def __init__(self):self.sent=[];self.workspace=None;self.mode='qq';self.uncertain=False;self.on_status=None;self.state='completed'
    async def call(self,**body):
        if body['action']=='open':
            self.workspace=Path(body['workspace']);return {'sessionId':body.get('sessionId') or 'session-bluefish-'+body['conversationId'],'mode':self.mode,'cursor':0}
        if body['action']=='send':
            self.sent.append(body)
            if self.uncertain:raise BridgeError('connection lost after admission')
            out=self.workspace/'outputs'/body['requestId'];out.mkdir(parents=True,exist_ok=True)
            (out/'report.md').write_text('Synthetic report','utf-8');(out/'result.json').write_text(json.dumps({'completed':True,'summary':'Synthetic report','verification':'Read output','limitations':'source has a blank field'}),'utf-8')
            return {'accepted':True}
        if body['action']=='status':
            if self.on_status:self.on_status()
            return {'mode':self.mode,'run':{'state':self.state,'text':'Synthetic reply','tools':0}}
        if body['action']=='cancel':self.state='cancelled';return {'accepted':True}
        if body['action']=='handoff':raise BridgeError('Desktop is busy')
        raise AssertionError(body)

class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=JobStore(self.root/'data');self.registry=Conversations(self.store,self.root/'work');self.conv=self.registry.active('owner');self.channel=FakeChannel();self.worker=SharedWorker(self.store,self.channel,self.registry)
        self.helper=patch('bluefish_agent.shared_sessions.prepare_workspace',new=AsyncMock());self.helper.start()
    async def asyncTearDown(self):self.helper.stop();self.temp.cleanup()
    def job(self,key,kind='chat'):return self.store.create('owner',key,'Synthetic requirement',conversation_id=self.conv['id'],kind=kind)
    async def test_two_turns_share_one_engine_and_workspace(self):
        a=self.job('one');await self.worker.run_job(self.store.claim());b=self.job('two');await self.worker.run_job(self.store.claim())
        first=self.store.get(a['id'],'owner');second=self.store.get(b['id'],'owner');self.assertEqual(first['session_id'],second['session_id']);self.assertEqual(first['state'],'completed');self.assertEqual(second['state'],'completed')
        self.assertEqual(self.channel.sent[0]['sessionId'],self.channel.sent[1]['sessionId']);self.assertEqual(self.store.event_counts()['pending'],2)
    async def test_current_turn_artifacts_are_not_hidden_by_old_files(self):
        workspace=Path(self.conv['workspace']);old=workspace/'outputs/old';old.mkdir(parents=True)
        for i in range(30):(old/f'{i}.md').write_text('old')
        from bluefish_agent.task_delivery import ComputerExecutor
        j=self.job('task','task');await ComputerExecutor(self.worker).run_job(self.store.claim());actual=self.store.get(j['id'],'owner')
        self.assertEqual(actual['state'],'completed');self.assertEqual([a['name'] for a in actual['artifacts']],['report.md'])
        (workspace/'outputs'/j['id']/'report.md').write_text('desktop edit')
        self.assertEqual((self.root/'work'/j['id']/'outputs/report.md').read_text(),'Synthetic report')
    async def test_unknown_admission_never_falls_back_or_resubmits(self):
        self.channel.uncertain=True;j=self.job('uncertain');await self.worker.run_job(self.store.claim());self.assertEqual(self.store.get(j['id'],'owner')['state'],'interrupted');self.assertEqual(len(self.channel.sent),1)
        self.assertIsNone(self.store.claim())
    async def test_structured_verification_does_not_reject_valid_artifacts(self):
        original=self.channel.call
        async def call(**body):
            result=await original(**body)
            if body['action']=='send':
                file=self.channel.workspace/'outputs'/body['requestId']/'result.json'
                receipt=json.loads(file.read_text('utf-8'));receipt['verification']={'method':'read','checks':['file exists']}
                file.write_text(json.dumps(receipt),'utf-8')
            return result
        from bluefish_agent.task_delivery import ComputerExecutor
        self.channel.call=call;j=self.job('structured','task');await ComputerExecutor(self.worker).run_job(self.store.claim())
        self.assertEqual(self.store.get(j['id'],'owner')['state'],'completed')
    async def test_desktop_ownership_prevents_qq_execution(self):
        self.channel.mode='desktop';j=self.job('handoff');await self.worker.run_job(self.store.claim());self.assertEqual(self.store.get(j['id'],'owner')['state'],'handed_off');self.assertEqual(self.channel.sent,[])
    async def test_cancel_before_send_does_not_invoke_model(self):
        j=self.job('cancel');claimed=self.store.claim();self.store.cancel(j['id'],'owner');await self.worker.run_job(claimed)
        self.assertEqual(self.store.get(j['id'],'owner')['state'],'cancelled');self.assertEqual(self.channel.sent,[])
    async def test_live_cancel_uses_shared_runtime_cancel(self):
        j=self.job('live-cancel');self.channel.state='running'
        self.channel.on_status=lambda:self.store.cancel(j['id'],'owner')
        with patch('bluefish_agent.shared_sessions.asyncio.sleep',new=AsyncMock()):await self.worker.run_job(self.store.claim())
        self.assertEqual(self.store.get(j['id'],'owner')['state'],'cancelled')
    async def test_missing_persisted_workspace_is_not_recreated(self):
        j=self.job('before-move');await self.worker.run_job(self.store.claim());conv=self.registry.active('owner');workspace=Path(conv['workspace']);target=self.root/'moved'
        assert workspace.resolve().is_relative_to(self.root.resolve()) and target.resolve().is_relative_to(self.root.resolve())
        workspace.rename(target)
        with self.assertRaises(BridgeError):await self.worker.bind(conv)
        self.assertFalse(workspace.exists())
