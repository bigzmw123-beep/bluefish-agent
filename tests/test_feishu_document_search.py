import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bluefish_agent.feishu_reader import LarkCLI,TransientReadError
from bluefish_agent.feishu_sender import SendingCLI
from bluefish_agent.teleagent_inbox import PersonalInbox
from bluefish_agent.business.feishu.document_search import document_queries,search_documents,candidate_owners
from bluefish_agent.business.feishu.materials import MaterialService
from bluefish_agent.business.feishu.tools import PersonalTools

URL='https://example.feishu.cn/wiki/Document123'


class DocumentSearchTests(unittest.TestCase):
    def test_generic_document_suffix_does_not_hide_colleague_document(self):
        calls=[]
        def call(*args):
            term=args[args.index('--query')+1];calls.append(term)
            results=[] if term=='开发软件文档' else [{'title_highlighted':'<h>开发软件</h>','entity_type':'WIKI','result_meta':{'url':URL,'doc_types':'DOCX','owner_id':'ou_colleague','owner_name':'同事'}}]
            return {'data':{'results':results,'has_more':False}}
        result=search_documents(SimpleNamespace(call=call),'开发软件文档')
        self.assertEqual(calls,['开发软件文档','开发软件'])
        self.assertEqual(result['results'][0]['result_meta']['owner_id'],'ou_colleague')
        self.assertEqual(result['results'][0]['title'],'开发软件')

    def test_empty_generic_query_does_not_add_empty_search(self):
        self.assertEqual(document_queries('PRD'),['PRD'])
        self.assertEqual(document_queries('产品需求文档 云小栈'),['产品需求文档 云小栈','云小栈'])

    def test_unrelated_search_hit_owner_cannot_authorize_contact(self):
        data={'goal':'找开发软件文档','unverified_candidate':{'url':URL},'steps':[{'tool':'search_docs','result':{'results':[
            {'result_meta':{'url':'https://example.feishu.cn/wiki/Other','owner_id':'ou_other','owner_name':'另一人'}},
            {'title':'开发软件','result_meta':{'url':URL,'owner_id':'ou_author','owner_name':'作者'}}]}}]}
        self.assertEqual([p['user_id'] for p in candidate_owners(data)],['ou_author'])
        data['steps'][0]['result']['results'][-1]['title']='无关资料'
        self.assertEqual(candidate_owners(data),[])

    def test_actual_candidate_owner_requires_fresh_matching_identity(self):
        tools=PersonalTools.__new__(PersonalTools);tools.policy=lambda:{'responsibilities':{}}
        data={'goal':'找开发软件文档','unverified_candidate':{'url':URL},'steps':[
            {'tool':'search_docs','result':{'results':[{'title':'开发软件','result_meta':{'url':URL,'owner_id':'ou_author','owner_name':'作者'}}]}},
            {'tool':'read_card','result':{'source':'visible_person_card','person':{'name':'作者','user_id':'ou_author'},'signature':''}}]}
        self.assertTrue(tools.responsible_allowed('作者',data))
        data['steps'][-1]['result']['person']['user_id']='ou_other'
        self.assertFalse(tools.responsible_allowed('作者',data))


class SafeRetryTests(unittest.TestCase):
    def test_query_parse_failure_retries_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli=LarkCLI(Path(tmp)/'cli.exe',Path(tmp))
            bad=SimpleNamespace(returncode=0,stdout='',stderr='')
            good=SimpleNamespace(returncode=0,stdout=json.dumps({'ok':True,'identity':'user','data':{'results':[]}}),stderr='')
            with patch('bluefish_agent.feishu_reader.subprocess.run',side_effect=[bad,good]) as execute:
                self.assertEqual(cli.call('docs','+search','--as','user')['data']['results'],[])
                self.assertEqual(execute.call_count,2)

    def test_unknown_send_result_is_never_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli=SendingCLI(Path(tmp)/'cli.exe',Path(tmp))
            bad=SimpleNamespace(returncode=0,stdout='',stderr='')
            with patch('bluefish_agent.feishu_reader.subprocess.run',return_value=bad) as execute:
                with self.assertRaises(TransientReadError):cli.call('im','+messages-send','--as','user','--text','内容')
                self.assertEqual(execute.call_count,1)


class CatalogRefreshTests(unittest.TestCase):
    def test_new_child_and_updated_title_become_searchable_after_bounded_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            reader=SimpleNamespace(root=Path(tmp),cli=SimpleNamespace(account=lambda:('acct','本人')))
            inbox=PersonalInbox(reader,None);changed=[False];calls=[]
            def page(kind,space='',parent='',token=''):
                calls.append((kind,space,parent))
                if kind=='spaces':return {'items':[{'space_id':'space1'}]}
                if not parent:return {'items':[{'node_token':'parent','title':'新标题' if changed[0] else '旧标题','has_child':True}]}
                return {'items':[{'node_token':'newdoc','title':'开发软件','has_child':False}]} if changed[0] else {'items':[]}
            service=MaterialService(inbox,SimpleNamespace(catalog_page=page))
            for _ in range(3):service.tick()
            self.assertEqual(service.search('acct','开发软件文档'),[])
            changed[0]=True
            with inbox.db() as db:db.execute('UPDATE catalog_pages SET updated=?',(time.time()-100,))
            count=service.refresh(6)
            self.assertLessEqual(count,6)
            self.assertEqual(service.search('acct','开发软件文档')[0]['title'],'开发软件')
            self.assertEqual(service.search('acct','新标题')[0]['title'],'新标题')

    def test_search_metadata_does_not_replace_cached_document_body(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox=PersonalInbox(SimpleNamespace(root=Path(tmp),cli=SimpleNamespace(account=lambda:('a','本人'))),None)
            service=MaterialService(inbox,SimpleNamespace())
            service.index('a',URL,'','完整正文包含特有验收要求')
            service.index('a',URL,'开发软件','短摘要',{'owner_id':'ou_author'})
            result=service.search('a','开发软件文档')
            self.assertEqual(result[0]['preview'],'完整正文包含特有验收要求')
            service.index('a',URL,'','最新完整正文')
            refreshed=service.search('a','开发软件文档')[0]
            self.assertEqual(refreshed['result_meta']['owner_id'],'ou_author')
            self.assertEqual(refreshed['preview'],'最新完整正文')
