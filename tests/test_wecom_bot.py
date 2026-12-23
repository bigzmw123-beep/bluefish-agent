import tempfile,unittest,time
from pathlib import Path
from bluefish_agent.wecom_bot import BotHandoff

class Client:
    def __init__(self):self.sent=[];self.replies=[];self.fail=False;self.reply_fail=False
    async def send_message(self,user,body):
        self.sent.append((user,body))
        if self.fail:raise TimeoutError('unknown result')
        return {'errcode':0,'headers':{'req_id':'test'}}
    async def reply_stream(self,frame,stream_id,text,finish):
        self.replies.append(text)
        if self.reply_fail:raise TimeoutError('response lost')
        return {'errcode':0}

class BotTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.path=Path(self.tmp.name)/'bot.sqlite3';self.client=Client();self.bot=BotHandoff(self.path,'test-bot',self.client);self.number=0
    async def message(self,user,text,**extra):
        self.number+=1;body={'msgid':str(self.number),'from':{'userid':user},'msgtype':'text','chattype':'single','text':{'content':text}};body.update(extra);await self.bot.handle({'body':body,'headers':{'req_id':'r'+str(self.number)}})
    async def bind(self):
        codes=self.bot.pairing_codes();await self.message('real-a',codes['A']);await self.message('real-b',codes['B'])
    def tasks(self):
        with self.bot.store.db() as db:return [dict(r) for r in db.execute('SELECT * FROM handoff_tasks ORDER BY created')]
    async def test_binding_uses_callback_identity_not_text_names(self):
        codes=self.bot.pairing_codes();await self.message('real-a',codes['A']);await self.message('real-a',codes['B']);self.assertEqual(self.bot.peers(),{'A':'real-a'});await self.message('real-b',codes['B']);self.assertEqual(self.bot.peers()['B'],'real-b')
    async def test_expired_and_foreign_pairing_code_rejected(self):
        codes=self.bot.pairing_codes();value=self.bot.codes['A'];self.bot.codes['A']=(value[0],0,value[2]);await self.message('a',codes['A']);await self.message('b','绑定 B '+'0'*16);self.assertEqual(self.bot.peers(),{})
    async def test_a_to_b_to_a_with_sender_enforcement(self):
        await self.bind();await self.message('real-a','转交给B 周五评审能用上测试报告吗？');task=self.tasks()[0];self.assertEqual(self.client.sent[0][0],'real-b');self.assertEqual(task['issuer'],'real-a');self.assertEqual(task['recipient'],'real-b');await self.message('real-a','回复 '+task['task_id']+' forged');self.assertEqual(self.tasks()[0]['state'],'pending');await self.message('real-b','回复 '+task['task_id']+' 可以，周五上午出初稿。');self.assertEqual(self.tasks()[0]['state'],'replied');self.assertEqual(self.client.sent[-1][0],'real-a')
    async def test_identical_text_two_messages_are_two_tasks(self):
        await self.bind();await self.message('real-a','转交给B same');await self.message('real-a','转交给B same');a,b=self.tasks();await self.message('real-b','回复 '+b['task_id']+' second');a,b=self.tasks();self.assertNotEqual(a['task_id'],b['task_id']);self.assertEqual(a['state'],'pending');self.assertEqual(b['reply'],'second')
    async def test_same_message_id_not_replayed_after_restart(self):
        await self.bind();frame={'body':{'msgid':'stable','from':{'userid':'real-a'},'msgtype':'text','chattype':'single','text':{'content':'转交给B once'}}};await self.bot.handle(frame);self.bot=BotHandoff(self.path,'test-bot',self.client);await self.bot.handle(frame);self.assertEqual(len(self.tasks()),1);self.assertEqual(len(self.client.sent),1)
    async def test_unknown_member_and_group_cannot_dispatch(self):
        await self.bind();await self.message('stranger','转交给B unauthorized');await self.message('real-a','转交给B group',chattype='group');self.assertEqual(self.tasks(),[])
    async def test_b_cannot_create_or_reply_twice(self):
        await self.bind();await self.message('real-b','转交给B forged');self.assertEqual(self.tasks(),[]);await self.message('real-a','转交给B work');task=self.tasks()[0];await self.message('real-b','回复 '+task['task_id']+' one');await self.message('real-b','回复 '+task['task_id']+' two');self.assertEqual(self.tasks()[0]['reply'],'one');self.assertEqual(len(self.client.sent),2)
    async def test_task_preserved_on_push_timeout(self):
        await self.bind();self.client.fail=True;await self.message('real-a','转交给B saved');task=self.tasks()[0];self.assertEqual(task['state'],'pending');self.assertEqual(task['task_notice'],'failed');self.assertIn('任务已保留',self.client.replies[-1])
    async def test_reply_preserved_on_result_push_failure(self):
        await self.bind();await self.message('real-a','转交给B work');task=self.tasks()[0];self.client.fail=True;await self.message('real-b','回复 '+task['task_id']+' saved');task=self.tasks()[0];self.assertEqual(task['reply'],'saved');self.assertEqual(task['result_notice'],'failed')
    async def test_response_lost_does_not_reexecute_task(self):
        await self.bind();self.client.reply_fail=True;frame={'body':{'msgid':'uncertain','from':{'userid':'real-a'},'msgtype':'text','chattype':'single','text':{'content':'转交给B work'}}};await self.bot.handle(frame);await self.bot.handle(frame);self.assertEqual(len(self.tasks()),1);self.assertEqual(len(self.client.sent),1)
    async def test_separate_bot_ids_do_not_share_peers(self):
        await self.bind();other=BotHandoff(self.path,'other-bot',self.client);self.assertEqual(other.peers(),{})
    async def test_missing_sender_or_message_identity_rejected(self):
        await self.bind();await self.message('real-a','转交给B missing',msgid='');await self.message('real-a','转交给B missing',**{'from':{}});self.assertEqual(self.tasks(),[])
