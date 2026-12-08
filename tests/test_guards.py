import asyncio,json,sqlite3,tempfile,unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from bluefish_agent.validation import InvalidOutput,OutputRejected,generate_validated
from bluefish_agent.planning import protect_text,protect_current_request,validate_plan
from bluefish_agent.grounding import verify,documents_from_result
from bluefish_agent import datasets
from bluefish_agent.execution import RequestExecutor
from bluefish_agent.host import recent_messages

class GuardTests(unittest.IsolatedAsyncioTestCase):
    async def test_host_strict_recent_signature_and_wrapper(self):
        class StrictMessages:
            async def get_recent(self,chat_id,limit=10):return {'success':True,'messages':[{'user_id':'owner'}]}
        result=await recent_messages(SimpleNamespace(message=StrictMessages()),'scope',hours=168)
        self.assertEqual(result,[{'user_id':'owner'}])
        ctx=SimpleNamespace(call_capability=AsyncMock(return_value=[{'user_id':'owner'}]))
        await recent_messages(ctx,'scope',limit=12,hours=168)
        ctx.call_capability.assert_awaited_once_with('message.get_recent',chat_id='scope',limit=12,hours=168)
        ctx.call_capability.return_value={'success':False,'error':'unavailable'}
        with self.assertRaises(RuntimeError):await recent_messages(ctx,'scope')
    async def test_generation_repair_has_no_dispatch(self):
        generated=AsyncMock(side_effect=['','{"ok":true}'])
        from bluefish_agent.validation import json_object
        result=await generate_validated(generated,json_object)
        self.assertEqual(result.attempts,2);self.assertEqual(result.errors,('empty_response',));self.assertTrue(result.value['ok'])
    async def test_exhaustion_is_bounded(self):
        generated=AsyncMock(return_value='broken')
        from bluefish_agent.validation import json_object
        with self.assertRaises(OutputRejected):await generate_validated(generated,json_object)
        self.assertEqual(generated.await_count,2)
    async def test_cancellation_is_not_repaired(self):
        generated=AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):await generate_validated(generated,lambda x:x)
        self.assertEqual(generated.await_count,1)
    async def test_no_silent_rewrite_or_whitespace_normalization(self):
        protect_text('bluefish_speak',{'text':' 你好\n'},'逐字发送： 你好\n')
        with self.assertRaises(InvalidOutput):protect_text('bluefish_speak',{'text':'你好'},'逐字发送： 你好\n')
    async def test_every_plan_call_validated_before_dispatch(self):
        calls={'decision':'execute','calls':[{'operation':'a','arguments':{}},{'operation':'unknown','arguments':{}}]}
        with self.assertRaises(InvalidOutput):validate_plan(json.dumps(calls),[{'name':'a','parameters':{}}],'test',lambda a,s:None)
    async def test_real_context_excludes_bot_other_scope_and_stale(self):
        def m(text,stamp=100,uid='human',scope='s'):return {'processed_plain_text':text,'timestamp':stamp,'user_id':uid,'stream_id':scope}
        ctx=SimpleNamespace(message=SimpleNamespace(get_recent=AsyncMock(return_value=[m('原文：真的'),m('原文：假的',uid='bot'),m('原文：假的',scope='other')])) )
        await protect_current_request(ctx,'s','bluefish_speak',{'text':'真的'},'bot',now=100)
        ctx.message.get_recent.return_value=[m('原文：真的',stamp=1)]
        with self.assertRaises(InvalidOutput):await protect_current_request(ctx,'s','bluefish_speak',{'text':'真的'},'bot',now=1000)
    async def test_fabricated_quote_and_cross_scope_are_rejected(self):
        docs=[{'id':'a','scope':'s','text':'肥鱼赢了两局。'},{'id':'b','scope':'other','text':'另一人的私事。'}]
        for citation in [{'source_id':'a','quote':'肥鱼赢了十局。'},{'source_id':'b','quote':'另一人的私事。'}]:
            with self.assertRaises(InvalidOutput):verify(json.dumps({'answerable':True,'citations':[citation]}),docs,'s')
        self.assertTrue(verify(json.dumps({'answerable':True,'citations':[{'source_id':'a','quote':'赢了两局'}]}),docs,'s')['answerable'])
    async def test_publication_metadata_is_not_lost(self):
        result={'sources':[{'source':'qzone','records':[{'status':'uncertain','text':'海豹好可爱'}]}]}
        docs=documents_from_result(result,'s');self.assertIn('uncertain',docs[0]['text']);self.assertEqual(docs[0]['scope'],'s')

class DatasetTests(unittest.TestCase):
    def test_group_split_has_no_overlap_and_both_partitions(self):
        cases=datasets.assign_groups([{'group':str(n%8)} for n in range(54)])
        dev={c['group'] for c in cases if c['split']=='dev'};test={c['group'] for c in cases if c['split']=='test'}
        self.assertTrue(dev and test);self.assertFalse(dev&test)
    def test_redaction_is_local_and_consistent(self):
        r=datasets.Redactor(b'fixed',{'真实昵称':'人物甲'});secret='sk-'+'x'*32
        body='真实昵称 '+secret+' a@example.com 13812345678 C:\\private\\file.txt'
        text=r.text(body)
        for value in ('真实昵称',secret,'a@example.com','13812345678','private'):self.assertNotIn(value,text)
        self.assertEqual(text,r.text(body));self.assertNotEqual(r.identifier('one'),r.identifier('two'))
    def test_review_requires_quote_and_privacy_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            data={'cases':[{'id':'case','history':[{'id':'m','text':'我喜欢柠檬茶'}],'review':{'status':'unreviewed','privacy_reviewed':False}}]}
            datasets.write(Path(directory)/'draft.json',data);snap=datasets.read(directory)
            with self.assertRaises(ValueError):datasets.annotate(directory,snap['revision'],'case',{'privacy_reviewed':False,'answerable':False,'answer':None,'citations':[]})
            review={'privacy_reviewed':True,'answerable':True,'answer':'柠檬茶','citations':[{'source_id':'m','quote':'我喜欢柠檬茶'}]}
            saved=datasets.annotate(directory,snap['revision'],'case',review);self.assertEqual(saved['dataset']['cases'][0]['review']['status'],'reviewed')
            with self.assertRaises(ValueError):datasets.annotate(directory,snap['revision'],'case',review)
            with self.assertRaises(ValueError):datasets.freeze(directory)

class ExecutorTests(unittest.IsolatedAsyncioTestCase):
    def make(self,directory,generate,dispatch,authorize=None):
        return RequestExecutor(directory,[{'name':'write','description':'test','parameters':{}}],generate,dispatch,authorize or AsyncMock(return_value=True),lambda a,s:None)
    async def test_repair_and_same_message_replay_do_not_repeat_write(self):
        with tempfile.TemporaryDirectory() as directory:
            generate=AsyncMock(side_effect=['',json.dumps({'decision':'execute','calls':[{'operation':'write','arguments':{}}]})]);dispatch=AsyncMock(return_value={'success':True})
            e=self.make(directory,generate,dispatch)
            first=await e.run('s','message','test');second=await e.run('s','message','test')
            self.assertTrue(first['success'] and second['success']);self.assertEqual(generate.await_count,2);self.assertEqual(dispatch.await_count,1)
            with self.assertRaises(ValueError):await e.run('s','message','different')
    async def test_all_permissions_checked_before_first_write(self):
        with tempfile.TemporaryDirectory() as directory:
            plan=json.dumps({'decision':'execute','calls':[{'operation':'write','arguments':{}},{'operation':'write','arguments':{}}]})
            dispatch=AsyncMock();e=self.make(directory,AsyncMock(return_value=plan),dispatch,AsyncMock(side_effect=[True,False]))
            self.assertEqual((await e.run('s','id','test'))['decision'],'deny');dispatch.assert_not_called()
    async def test_second_unknown_write_does_not_replay_first_or_second(self):
        with tempfile.TemporaryDirectory() as directory:
            plan=json.dumps({'decision':'execute','calls':[{'operation':'write','arguments':{}},{'operation':'write','arguments':{}}]})
            dispatch=AsyncMock(side_effect=[{'success':True},ConnectionError('receipt lost')]);e=self.make(directory,AsyncMock(return_value=plan),dispatch)
            first=await e.run('s','id','test');second=await e.run('s','id','test')
            self.assertTrue(first['uncertain'] and second['uncertain']);self.assertEqual(dispatch.await_count,2)
    async def test_known_failure_skips_following_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            plan=json.dumps({'decision':'execute','calls':[{'operation':'write','arguments':{}},{'operation':'write','arguments':{}}]})
            dispatch=AsyncMock(return_value={'success':False});e=self.make(directory,AsyncMock(return_value=plan),dispatch)
            result=await e.run('s','id','test');self.assertFalse(result['success']);self.assertTrue(result['results'][1]['skipped']);self.assertEqual(dispatch.await_count,1)
