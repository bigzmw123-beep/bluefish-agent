import tempfile
import time
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from bluefish_agent.teleagent_inbox import PersonalInbox
from bluefish_agent.personal_coordinator import PersonalCoordinator

URL='https://example.feishu.cn/docx/Verified123'


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.sent=[];self.delegated=[]
        cli=SimpleNamespace(account=lambda:('acct','本人'))
        self.inbox=PersonalInbox(SimpleNamespace(root=Path(self.tmp.name),cli=cli),
            SimpleNamespace(send=lambda *args:self.sent.append(args) or {'message_id':'om_receipt'}))
        self.tools=SimpleNamespace(search_local=lambda q,d:{'matches':[]},search_docs=lambda q,d:{'url':URL},
            read_doc=lambda u,d:{'content':'云小栈产品说明，版本1.0'},responsible_allowed=lambda n,d:True,
            resolve_person=lambda n:('ou_responsible','oc_responsible'),share_allowed=lambda p,u:True)
        self.actions=[]
        self.c=PersonalCoordinator(self.inbox,self.tools,lambda d:self.actions.pop(0),lambda *a:self.delegated.append(a))

    def accept(self,mid='om_request'):
        sub={'peer':'ou_requester','chat':'oc_requester','since':0}
        msg={'message_id':mid,'sender':{'id':'ou_requester'},'create_time':time.time(),'msg_type':'text','content':'/任务 找云小栈文档，找不到问林小舟'}
        self.inbox.ingest('acct',sub,[msg])
        with self.inbox.db() as db:task=dict(db.execute('SELECT * FROM tasks WHERE message_id=?',(mid,)).fetchone())
        self.c.accept('acct',task)
        return task['task_id']

    def state(self,task):
        with self.inbox.db() as db:return dict(db.execute('SELECT * FROM agent_plans WHERE task=?',(task,)).fetchone())

    def test_search_read_verify_deliver_without_computer(self):
        task=self.accept()
        self.actions=[{'action':'search_docs','query':'云小栈'}, {'action':'read_doc','url':URL}, {'action':'finish','urls':[URL],'verification':[{'url':URL,'quote':'云小栈产品说明，版本1.0'}]}]
        for _ in range(3):self.c.advance()
        self.assertEqual(self.state(task)['state'],'completed')
        self.assertEqual(self.delegated,[])
        self.assertEqual(self.sent[-1][0],'ou_requester')

    def test_wait_survives_restart_and_reply_resumes_without_executor(self):
        task=self.accept();self.actions=[{'action':'ask','name':'林小舟'}]
        self.c.advance()
        self.assertEqual(self.state(task)['state'],'waiting')
        self.assertFalse(self.c.advance())
        restarted=PersonalCoordinator(self.inbox,self.tools,lambda d:{'action':'read_doc','url':URL},lambda *a:None)
        sub={'peer':'ou_responsible','chat':'oc_responsible'}
        msg={'message_id':'om_reply','sender':{'id':'ou_responsible'},'create_time':time.time()+1,'content':'[任务:'+task[:8]+'] '+URL}
        restarted.receive('acct',sub,[msg])
        self.assertEqual(self.state(task)['state'],'resuming')
        restarted.advance()
        self.assertIn(URL,json.loads(self.state(task)['data'])['checked'])
        self.assertEqual(self.delegated,[])

    def test_ambiguous_or_wrong_peer_reply_never_guessed(self):
        a=self.accept('om_a');b=self.accept('om_b')
        self.actions=[{'action':'ask','name':'林小舟'},{'action':'ask','name':'林小舟'}]
        self.c.advance();self.c.advance()
        msg={'message_id':'om_reply','sender':{'id':'ou_responsible'},'create_time':time.time()+1,'content':URL}
        self.c.receive('acct',{'peer':'ou_responsible','chat':'oc_responsible'},[msg])
        self.assertEqual(self.state(a)['state'],'waiting');self.assertEqual(self.state(b)['state'],'waiting')

    def test_no_delivery_without_read_or_share_permission(self):
        task=self.accept();self.actions=[{'action':'finish','urls':[URL],'verification':[{'url':URL,'quote':'云小栈产品说明，版本1.0'}]}]
        self.c.advance()
        self.assertEqual(self.state(task)['state'],'needs_clarification')
        self.assertNotIn(URL,self.sent[-1][1])

    def test_unknown_responsible_does_not_receive_message(self):
        task=self.accept();self.tools.responsible_allowed=lambda n,d:False
        self.actions=[{'action':'ask','name':'陌生人'}];self.c.advance()
        self.assertEqual(self.state(task)['state'],'needs_clarification')
        self.assertTrue(all(s[0]=='ou_requester' for s in self.sent))

    def test_only_computer_action_delegates_to_dsh(self):
        task=self.accept();self.actions=[{'action':'computer'}];self.c.advance()
        self.assertEqual(self.state(task)['state'],'delegated')
        self.assertEqual(len(self.delegated),1)

    def test_read_document_does_not_imply_permission_to_share(self):
        task=self.accept();self.tools.share_allowed=lambda p,u:False
        self.actions=[{'action':'read_doc','url':URL},{'action':'finish','urls':[URL],'verification':[{'url':URL,'quote':'云小栈产品说明，版本1.0'}]}]
        self.c.advance();self.c.advance()
        self.assertEqual(self.state(task)['state'],'needs_sharing')
        self.assertTrue(all(URL not in text for _,text,_ in self.sent))

    def test_wrong_task_tag_does_not_resume_unique_wait(self):
        task=self.accept();self.actions=[{'action':'ask','name':'林小舟'}];self.c.advance()
        self.c.receive('acct',{'peer':'ou_responsible','chat':'oc_responsible'},[{'message_id':'bad','sender':{'id':'ou_responsible'},'create_time':time.time()+1,'content':'[任务:deadbeef] '+URL}])
        self.assertEqual(self.state(task)['state'],'waiting')

    def test_real_core_accepts_feishu_delegation_origin(self):
        from bluefish_agent.assistant import JobStore
        from bluefish_agent.shared_sessions import Conversations
        from bluefish_agent.assistant_core import AssistantCore
        from bluefish_agent.feishu_agent import FeishuAgent
        from bluefish_agent.task_context import context
        root=Path(self.tmp.name)
        store=JobStore(root/'jobs')
        core=AssistantCore(store,Conversations(store,root/'workspaces'))
        core.register('dsh_desktop',object())
        adapter=FeishuAgent(self.inbox,core)
        task=self.accept()
        data=json.loads(self.state(task)['data'])
        adapter.delegate_computer('acct',task,data)
        with self.inbox.db() as db:job=db.execute('SELECT job FROM executions WHERE task=?',(task,)).fetchone()[0]
        self.assertEqual(context(store,job)['origin'],'feishu')

    def test_person_card_resolution_enters_same_task_wait(self):
        task=self.accept()
        self.tools.search_cards=lambda q,d:{'cards':[{'ref':'real_ref','name':'林小舟','signature':'负责云小栈文档'}]}
        self.tools.read_card=lambda ref,d:{'source':'visible_person_card','person':{'name':'林小舟','user_id':'ou_responsible'},'signature':'负责云小栈文档'}
        self.tools.responsible_allowed=lambda n,d:any(s['tool']=='read_card' for s in d['steps'])
        self.actions=[{'action':'search_local','query':'云小栈'},{'action':'search_cards','query':'云小栈'},
                      {'action':'read_card','card_ref':'real_ref'},{'action':'ask','name':'林小舟'}]
        for _ in range(4):self.c.advance()
        self.assertEqual(self.state(task)['state'],'waiting')
        data=json.loads(self.state(task)['data'])
        self.assertEqual(data['wait']['peer'],'ou_responsible')
        self.assertEqual(self.delegated,[])
