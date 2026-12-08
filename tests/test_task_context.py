import asyncio,json,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from bluefish_agent.assistant import JobStore
from bluefish_agent.task_context import save_input,prepare_inputs,assess
from bluefish_agent.dsh_history import publish
from bluefish_agent.qq_task_inputs import collect

class ContextTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=JobStore(self.root/'data');self.work=self.root/'work';self.work.mkdir()
    def tearDown(self):self.temp.cleanup()
    def test_input_scope_and_hash(self):
        item=save_input(self.store,'a','../../report.txt',b'input')
        self.assertEqual(item['name'],'report.txt')
        with self.assertRaises(ValueError):self.store.create('b','1','test',input_ids=[item['id']])
        job=self.store.create('a','1','test',input_ids=[item['id']]);workspace=self.work/job['id'];workspace.mkdir()
        self.assertEqual(len(prepare_inputs(self.store,job,workspace,self.work)),1)
        (self.store.directory/'inputs'/item['id']/item['name']).write_bytes(b'changed')
        with self.assertRaises(ValueError):prepare_inputs(self.store,job,workspace,self.work)
    def test_revision_snapshot_and_dedup(self):
        parent=self.store.create('a','p','old');self.store.claim();out=self.work/parent['id']/'outputs';out.mkdir(parents=True);f=out/'plan.md';f.write_text('old')
        from bluefish_agent.assistant import artifacts_in
        self.store.finish(parent['id'],'completed','old summary',artifacts=artifacts_in(out.parent))
        child=self.store.create('a','c','change',parent_id=parent['id']);workspace=self.work/child['id'];workspace.mkdir()
        prepare_inputs(self.store,child,workspace,self.work)
        self.assertEqual((workspace/'previous_outputs/outputs/plan.md').read_text(),'old')
        self.assertEqual(f.read_text(),'old')
        with self.assertRaises(ValueError):self.store.create('a','c','change')
        with self.assertRaises(ValueError):self.store.create('b','c','change',parent_id=parent['id'])
    def test_active_parent_rejected(self):
        parent=self.store.create('a','p','old')
        with self.assertRaises(ValueError):self.store.create('a','c','change',parent_id=parent['id'])
    def test_objective_rules_and_timeline(self):
        job=self.store.create('a','x','test');f=self.work/'report.md';f.write_text('day one','utf-8');items=[{'name':f.name,'relative_path':f.name}]
        result=assess(self.work,items,{'completed':True},[{'file':'report.md','contains':['missing']}]);self.assertFalse(result['file_checks_passed'])
        self.store.trace(job['id'],'tool','write');self.assertEqual(len(self.store.conversation(job['id'],'a')['messages']),2)
        with self.assertRaises(ValueError):self.store.conversation(job['id'],'b')
        with self.assertRaises(ValueError):self.store.create('a','bad','test',acceptance=[{'file':'../outside'}])
    def test_no_limitations_is_not_partial(self):
        result=assess(self.work,[{'name':'report.md'}],{'completed':True,'limitations':'无。'},[])
        self.assertEqual(result['limitations'],'')
        self.assertTrue(result['file_checks_passed'])
        limited=assess(self.work,[{'name':'report.md'}],{'completed':True,'limitations':'原文未指定科目'},[])
        self.assertFalse(limited['task_incomplete'])
        partial=assess(self.work,[{'name':'report.md'}],{'status':'partial','remaining_tasks':['尚缺第二份附件']},[])
        self.assertTrue(partial['task_incomplete'])
    def test_history_is_finished_only_and_never_overwrites(self):
        job=self.store.create('a','x','test');self.store.claim();self.store.update(job['id'],session_id='session-test')
        source=self.store.directory/'dsh-home/sessions/project/session-test';source.mkdir(parents=True);(source/'session.v4.jsonl.zstd').write_bytes(b'fake')
        dest=self.root/'desktop/sessions'
        with self.assertRaises(ValueError):publish(self.store,job['id'],'a',dest)
        self.store.finish(job['id'],'completed','done')
        self.assertTrue(publish(self.store,job['id'],'a',dest)['synced']);self.assertTrue(publish(self.store,job['id'],'a',dest)['already_present'])
        (dest/'project/session-test/session.v4.jsonl.zstd').write_bytes(b'user continuation')
        with self.assertRaises(ValueError):publish(self.store,job['id'],'a',dest)
    def test_qq_file_is_owner_bound(self):
        import time
        cache=self.root/'NapCat/cache';cache.mkdir(parents=True);file=cache/'report.txt';file.write_bytes(b'data')
        history={'status':'ok','data':{'messages':[{'sender':{'user_id':'owner'},'time':time.time(),'message':[{'type':'file','data':{'file_id':'file-1','name':'report.txt'}}]}]}}
        ctx=SimpleNamespace(api=SimpleNamespace(call=AsyncMock(side_effect=[history,{'status':'ok','data':{'file':str(file),'file_name':'report.txt'}}])))
        item=asyncio.run(collect(ctx,self.store,'s','owner',self.root));self.assertEqual(item['bytes'],4)
        ctx.api.call=AsyncMock(return_value=history)
        with self.assertRaises(ValueError):asyncio.run(collect(ctx,self.store,'s','other',self.root))
    def test_recovered_qq_command_uses_original_timestamp(self):
        import time
        cache=self.root/'NapCat/cache';cache.mkdir(parents=True);file=cache/'report.txt';file.write_bytes(b'original')
        anchor=time.time()-600
        command={'status':'ok','data':{'sender':{'user_id':'owner'},'time':anchor}}
        history={'status':'ok','data':{'messages':[{'sender':{'user_id':'owner'},'time':anchor-10,'message':[{'type':'file','data':{'file_id':'f','name':'report.txt'}}]}]}}
        ctx=SimpleNamespace(api=SimpleNamespace(call=AsyncMock(side_effect=[command,history,{'status':'ok','data':{'file':str(file)}}])))
        self.assertEqual(asyncio.run(collect(ctx,self.store,'s','owner',self.root,request_key='123'))['bytes'],8)
    def test_login_status_never_returns_credentials_or_qr_url(self):
        from bluefish_agent.qq_login import Login
        login=Login(self.root);login.call=AsyncMock(return_value={'isLogin':False,'loginPhase':'waiting_qrcode','qrcodeurl':'private','Credential':'private'})
        status=asyncio.run(login.status())
        self.assertEqual(status['loginPhase'],'waiting_qrcode');self.assertNotIn('qrcodeurl',status);self.assertNotIn('Credential',status)

if __name__=='__main__':unittest.main()
