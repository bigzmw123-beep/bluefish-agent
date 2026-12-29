from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from bluefish_agent.business.feishu.people_cards import PeopleCards
from bluefish_agent.business.feishu.tools import PersonalTools
from bluefish_agent.feishu_reader import ReadError


class CardsTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.account='a';self.signature='负责云小栈产品文档维护'
        self.person={'open_id':'ou_peer','localized_name':'林小舟','department':'产品部','is_cross_tenant':False,'p2p_chat_id':'oc_peer'}
        def call(*args):
            rows=[self.person] if '--user-ids' in args or '林小舟' in args else []
            return {'data':{'users':rows,'has_more':False}}
        self.cli=SimpleNamespace(account=lambda:(self.account,'本人'),call=call,
            read_user_profiles=lambda ids:{'data':{'user_profiles':[{'user_id':'ou_peer','description':{'default_value':self.signature}}]}})
        reader=SimpleNamespace(root=Path(self.tmp.name),cli=self.cli,joined_chats=lambda:[{'peer_id':'ou_peer'}])
        self.cards=PeopleCards(reader)

    def test_product_search_uses_signature_index_and_read_refreshes(self):
        result=self.cards.search('云小栈')
        self.assertEqual(len(result['cards']),1)
        self.assertIn('signature',result['cards'][0]['matched_fields'])
        card=self.cards.read(result['cards'][0]['ref'])
        self.assertEqual(card['person']['user_id'],'ou_peer')
        self.assertEqual(card['signature'],self.signature)

    def test_empty_signature_is_not_invented(self):
        self.signature=''
        self.assertEqual(self.cards.search('云小栈')['cards'],[])
        self.assertEqual(self.cards.search('林小舟')['cards'][0]['signature'],'')

    def test_card_ref_is_account_scoped(self):
        ref=self.cards.search('林小舟')['cards'][0]['ref']
        self.account='another-account'
        with self.assertRaises(ReadError):self.cards.read(ref)

    def test_only_department_match_does_not_authorize_contact(self):
        tools=PersonalTools.__new__(PersonalTools)
        tools.policy=lambda:{'responsibilities':{}}
        data={'goal':'找云小栈说明文档','steps':[
            {'tool':'search_cards','argument':'云小栈'},
            {'tool':'read_card','result':{'source':'visible_person_card','person':{'name':'林小舟'},'department':'云小栈部门','signature':''}}]}
        self.assertFalse(tools.responsible_allowed('林小舟',data))

    def test_same_name_needs_requester_department_confirmation(self):
        tools=PersonalTools.__new__(PersonalTools)
        tools.policy=lambda:{'responsibilities':{}}
        data={'goal':'找云小栈文档，向林小舟询问','steps':[{'tool':'search_cards','result':{'cards':[
            {'ref':'one','name':'林小舟','department':'产品部'},{'ref':'two','name':'林小舟','department':'测试部'}]}}]}
        self.assertFalse(tools.responsible_allowed('林小舟',data))
        data['steps'].append({'from_requester':True,'text':'产品部的林小舟'})
        self.assertFalse(tools.name_ambiguous('林小舟',data))
