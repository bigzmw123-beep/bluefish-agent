import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest

from bluefish_agent.teleagent_inbox import PersonalInbox
from bluefish_agent.business.feishu.coordinator import FeishuCoordinator
from bluefish_agent.business.feishu.tools import PersonalTools

URL='https://example.feishu.cn/docx/Verified123'


class ResponsibilityFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.sent=[];self.actions=[];self.signature='通话Mcp负责人';self.people=['林小舟'];self.searches=[]
        def send(peer,text,key):self.sent.append((peer,text,key));return {'message_id':'om_'+str(len(self.sent))}
        self.inbox=PersonalInbox(SimpleNamespace(root=Path(self.tmp.name),cli=SimpleNamespace(account=lambda:('acct','本人'))),SimpleNamespace(send=send))
        tools=PersonalTools.__new__(PersonalTools)
        tools.policy=lambda:{'responsibilities':{}}
        tools.owner_id=lambda:'ou_owner'
        tools.search_local=lambda q,d:{'matches':[]}
        tools.search_docs=lambda q,d:{'results':[]}
        tools.search_messages=lambda q,d:{'messages':[]}
        tools.search_cards=self.search_cards
        tools.read_card=lambda ref,d:{'source':'visible_person_card','person':{'name':ref,'user_id':'ou_peer'},'signature':self.signature}
        tools.resolve_inquiry=lambda name,d:('ou_peer','oc_peer')
        tools.share_allowed=lambda peer,urls:True
        tools.read_doc=lambda url,d:{'content':'通话MCP的完整说明，鉴权和参数示例。'}
        self.tools=tools
        self.c=FeishuCoordinator(self.inbox,tools,lambda d:self.actions.pop(0),lambda *args:self.fail('document discovery must not start DSH'))
        message={'message_id':'om_request','sender':{'id':'ou_owner'},'create_time':time.time(),'msg_type':'text','content':'/任务 找通话MCP文档'}
        self.inbox.ingest('acct',{'peer':'ou_owner','chat':'oc_owner','since':0},[message])
        with self.inbox.db() as db:task=dict(db.execute('SELECT * FROM tasks').fetchone())
        self.task=task['task_id'];self.c.accept('acct',task)

    def search_cards(self,query,data):
        self.searches.append(query)
        cards=[{'ref':name,'name':name,'signature':self.signature} for name in self.people] if query.casefold() in self.signature.casefold() else []
        return {'cards':cards,'coverage':'visible personal cards'}

    def state(self):
        with self.inbox.db() as db:row=db.execute('SELECT state,data FROM agent_plans WHERE task=?',(self.task,)).fetchone()
        return row[0],json.loads(row[1])

    def drive(self,limit=20):
        for _ in range(limit):
            if not self.c.advance():return
        self.fail('discovery did not terminate within budget')

    def test_model_giving_up_runs_cards_reads_and_inquiry(self):
        self.actions=[{'action':'search_local','query':'通话MCP'},{'action':'search_docs','query':'通话MCP'},{'action':'clarify'}]
        self.drive()
        state,data=self.state();self.assertEqual(state,'waiting')
        self.assertEqual(data['wait']['name'],'林小舟')
        self.assertEqual([s['tool'] for s in data['steps']][-2:],['search_cards','read_card'])
        self.assertTrue(any(peer=='ou_peer' for peer,_,_ in self.sent))

    def test_empty_card_does_not_guess_or_send_to_colleague(self):
        self.signature=''
        self.actions=[{'action':'search_local','query':'通话MCP'},{'action':'clarify'}]
        self.drive()
        self.assertEqual(self.state()[0],'needs_clarification')
        self.assertGreaterEqual(len(self.searches),1)
        self.assertFalse(any(peer=='ou_peer' for peer,_,_ in self.sent))
        self.assertIn('可见同事名片',self.sent[-1][1])

    def test_two_verified_people_require_clarification(self):
        self.people=['林小舟','李四']
        self.actions=[{'action':'search_docs','query':'通话MCP'},{'action':'clarify'}]
        self.drive()
        self.assertEqual(self.state()[0],'needs_clarification');self.assertIn('多个候选',self.sent[-1][1])
        self.assertFalse(any(peer=='ou_peer' for peer,_,_ in self.sent))

    def test_search_budget_falls_back_then_reply_has_fresh_read_budget(self):
        self.actions=[{'action':'search_local','query':'通话MCP'}];self.c.advance()
        _,data=self.state();data['step']=12;self.c.save('acct',self.task,'searching',data)
        self.drive();self.assertEqual(self.state()[0],'waiting')
        reply={'message_id':'om_material','sender':{'id':'ou_peer'},'create_time':time.time()+1,'content':'[任务:'+self.task[:8]+'] '+URL}
        self.c.receive('acct',{'peer':'ou_peer','chat':'oc_peer'},[reply])
        self.assertEqual(self.state()[1]['step'],0)
        self.actions=[{'action':'read_doc','url':URL},{'action':'finish','urls':[URL],'verification':[{'url':URL,'quote':'通话MCP的完整说明'}]}]
        self.drive();self.assertEqual(self.state()[0],'completed')

    def test_placeholder_body_does_not_skip_person_search(self):
        self.tools.read_doc=lambda url,d:{'content':'# 通话MCP'}
        self.actions=[{'action':'search_docs','query':'通话MCP'},{'action':'read_doc','url':URL}]
        self.drive();self.assertEqual(self.state()[0],'waiting')
        self.assertTrue(self.searches)

    def test_successful_document_does_not_unnecessarily_contact_people(self):
        self.actions=[{'action':'read_doc','url':URL},{'action':'finish','urls':[URL],'verification':[{'url':URL,'quote':'通话MCP的完整说明'}]}]
        self.drive();self.assertEqual(self.state()[0],'completed')
        self.assertEqual(self.searches,[])
        self.assertFalse(any(peer=='ou_peer' for peer,_,_ in self.sent))

    def test_requester_can_prohibit_contacting_people(self):
        _,data=self.state();data['goal']+='，不要联系同事';self.c.save('acct',self.task,'searching',data)
        self.actions=[{'action':'search_docs','query':'通话MCP'},{'action':'clarify'}]
        self.drive();self.assertEqual(self.searches,[])
        self.assertFalse(any(peer=='ou_peer' for peer,_,_ in self.sent))

    def test_verified_role_does_not_override_explicit_person_exclusion(self):
        data={'goal':'找通话MCP文档，不要联系林小舟','steps':[{'tool':'search_cards','argument':'通话MCP','result':{'cards':[{'ref':'r','name':'林小舟'}]}},
            {'tool':'read_card','argument':'r','result':{'source':'visible_person_card','person':{'name':'林小舟'},'signature':'通话Mcp负责人'}}]}
        self.assertFalse(self.tools.responsible_allowed('林小舟',data))

    def test_old_responsibility_signature_does_not_override_fresh_card(self):
        data={'goal':'找通话MCP文档','steps':[{'tool':'search_cards','argument':'通话MCP','result':{'cards':[{'ref':'r','name':'林小舟'}]}},
            {'tool':'read_card','argument':'r','result':{'source':'visible_person_card','person':{'name':'林小舟'},'signature':'通话Mcp负责人'}},
            {'tool':'read_card','argument':'r','result':{'source':'visible_person_card','person':{'name':'林小舟'},'signature':'不再负责通话MCP'}}]}
        self.assertFalse(self.tools.responsible_allowed('林小舟',data))
