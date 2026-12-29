import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from bluefish_agent.teleagent_inbox import PersonalInbox
from bluefish_agent.business.feishu.coordinator import FeishuCoordinator
from bluefish_agent.business.feishu.task_router import TaskRouter
from bluefish_agent.business.feishu.message_classifier import MessageClassifier


class RouterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.sent=[];self.number=0
        self.cli=SimpleNamespace(account=lambda:('a','本人'))
        def send(*args):
            self.sent.append(args);return {'message_id':'om_reply_'+str(len(self.sent))}
        self.inbox=PersonalInbox(SimpleNamespace(root=Path(self.tmp.name),cli=self.cli),SimpleNamespace(send=send))
        self.core=SimpleNamespace(store=SimpleNamespace(cancel=lambda *a:None))
        with self.inbox.db() as db:db.execute('CREATE TABLE executions(account TEXT,task TEXT,job TEXT,scope TEXT,claim TEXT)')
        tools=SimpleNamespace()
        self.coordinator=FeishuCoordinator(self.inbox,tools,lambda d:None,lambda *a:self.fail('DSH must not be invoked by router'))
        self.model=lambda packet:{'action':'new_task','task_id':''}
        self.router=TaskRouter(self.inbox,self.coordinator,self.core,MessageClassifier(lambda packet:self.model(packet)))
        self.sub={'peer':'ou_peer','chat':'oc_peer','since':0}

    def message(self,text,**extra):
        self.number+=1
        return {'message_id':'om_'+str(self.number),'sender':{'id':self.sub['peer']},'create_time':time.time()+1,
                'msg_type':'text','content':text,**extra}

    def route(self,text,**extra):
        msg=self.message(text,**extra)
        self.router.capture('a',self.sub,[msg]);self.router.process_once()
        return msg

    def task(self,goal='查找云小栈文档',state='searching'):
        msg=self.message('/任务 '+goal)
        self.inbox.ingest('a',self.sub,[msg])
        with self.inbox.db() as db:task=dict(db.execute('SELECT * FROM tasks WHERE message_id=?', (msg['message_id'],)).fetchone())
        self.coordinator.accept('a',task)
        with self.inbox.db() as db:data=json.loads(db.execute('SELECT data FROM agent_plans WHERE task=?',(task['task_id'],)).fetchone()[0])
        if state=='waiting':data['wait']={'peer':self.sub['peer'],'chat':self.sub['chat'],'since':time.time()-10,'message_id':'om_question'}
        self.coordinator.save('a',task['task_id'],state,data)
        return task['task_id'],msg

    def plan(self,task):
        with self.inbox.db() as db:
            row=db.execute('SELECT state,data FROM agent_plans WHERE task=?',(task,)).fetchone()
        return row[0],json.loads(row[1])

    def test_chat_never_creates_task(self):
        self.route('今天忙不忙？')
        with self.inbox.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM tasks').fetchone()[0],0)
        self.assertEqual(len(self.sent),1)

    def test_natural_task_and_duplicate_after_restart_create_once(self):
        msg=self.route('把云小栈的说明文档发我')
        restarted=TaskRouter(self.inbox,self.coordinator,self.core,self.router.classifier)
        self.assertEqual(restarted.capture('a',self.sub,[msg]),0)
        self.assertFalse(restarted.process_once())
        with self.inbox.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM tasks').fetchone()[0],1)
        self.assertEqual(len(self.sent),1)
        self.assertIn('收到',self.sent[0][1])
        self.assertTrue(self.sent[0][2].startswith('ack-'))

    def test_status_uses_actual_wait_and_cancel_cannot_resume(self):
        task,_=self.task(state='waiting')
        self.route('文档找到了吗？')
        self.assertIn('等待同事',self.sent[-1][1])
        self.route('那个先不用找了')
        self.assertEqual(self.plan(task)[0],'cancelled')
        self.route('[任务:'+task[:8]+'] 继续')
        self.assertEqual(self.plan(task)[0],'cancelled')

    def test_two_tasks_ambiguous_followup_does_not_select_latest(self):
        a,_=self.task('查文档');b,_=self.task('整理报告')
        self.route('继续那个')
        self.assertIn('哪项任务',self.sent[-1][1])
        self.assertEqual(self.plan(a)[0],'searching');self.assertEqual(self.plan(b)[0],'searching')

    def test_requirements_kept_verbatim_and_original_goal_unchanged(self):
        task,_=self.task()
        self.route('我要最新版，再找找')
        state,data=self.plan(task)
        self.assertEqual(state,'resuming')
        self.assertEqual(data['original_goal'],'查找云小栈文档')
        self.assertEqual(data['requirements'][0]['text'],'我要最新版，再找找')

    def test_ack_archived_but_does_not_wake_waiter(self):
        task,_=self.task(state='waiting')
        self.route('[任务:'+task[:8]+'] 收到')
        state,data=self.plan(task)
        self.assertEqual(state,'waiting')
        self.assertEqual(len(data['received_replies']),1)
        self.assertEqual(self.sent,[])

    def test_link_reply_resumes_only_its_task(self):
        task,_=self.task(state='waiting')
        self.route('[任务:'+task[:8]+'] https://example.feishu.cn/docx/real123')
        self.assertEqual(self.plan(task)[0],'resuming')

    def test_foreign_task_even_if_model_selects_it_is_rejected(self):
        task,_=self.task()
        self.sub={'peer':'ou_other','chat':'oc_other','since':0}
        self.model=lambda packet:{'action':'cancel','task_id':task}
        self.route('取消那个')
        self.assertEqual(self.plan(task)[0],'searching')
        self.assertIn('哪项任务',self.sent[-1][1])

    def test_explicit_reply_relation_wins_over_tag(self):
        task,original=self.task();other,_=self.task('整理报告')
        message=self.message('[任务:'+other[:8]+'] 改成最新版',parent_id=original['message_id'])
        candidates=self.router.candidates('a',self.sub['chat'],self.sub['peer'])
        self.assertEqual(self.router.reference('a',message,candidates),(task,False))

    def test_context_is_scoped_by_account_and_peer(self):
        self.route('你好')
        self.assertEqual(self.router.context.snapshot('a','oc_other','ou_other')['recent'],[])
        self.assertEqual(self.router.context.snapshot('b','oc_peer','ou_peer')['recent'],[])

    def test_followup_during_execution_waits_for_current_run(self):
        task,_=self.task(state='delegated')
        old_claim=self.plan(task)[1]['claim']
        self.route('我要最新版，再找找')
        state,data=self.plan(task)
        self.assertEqual(state,'delegated')
        self.assertTrue(data['resume_after_execution'])
        self.assertNotEqual(data['claim'],old_claim)

    def test_cancelled_state_cannot_be_overwritten_by_old_coordinator(self):
        task,_=self.task()
        old=self.plan(task)[1]
        self.router.cancel('a',task)
        self.assertFalse(self.coordinator.save('a',task,'searching',old))
        self.assertEqual(self.plan(task)[0],'cancelled')

    def test_outgoing_echo_never_routes_as_new_task(self):
        self.inbox.sender.is_outbound=lambda *args:True
        self.assertEqual(self.router.capture('a',self.sub,[self.message('/任务 假回声')]),0)
        self.assertFalse(self.router.process_once())

    def test_context_summary_does_not_replace_original_goal(self):
        task,_=self.task('整理报告，必须包含测试结论')
        for i in range(15):self.router.context.append('a','oc_peer','ou_peer',str(i),'user','闲聊'+str(i),i)
        snapshot=self.router.context.snapshot('a','oc_peer','ou_peer')
        self.assertEqual(len(snapshot['recent']),10)
        self.assertTrue(snapshot['summary'])
        self.assertEqual(self.plan(task)[1]['goal'],'整理报告，必须包含测试结论')
