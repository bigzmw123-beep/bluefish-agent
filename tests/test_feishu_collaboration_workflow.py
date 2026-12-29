import asyncio
import hashlib
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.teleagent_inbox import PersonalInbox
from bluefish_agent.feishu_agent import FeishuAgent
from bluefish_agent.feishu_reader import APIError, ReadError
from bluefish_agent.business.feishu.coordinator import FeishuCoordinator
from bluefish_agent.business.feishu.materials import MaterialService
from bluefish_agent.business.feishu.permissions import PermissionService
from bluefish_agent.business.feishu.resource_api import ResourceAPI
from bluefish_agent.business.feishu.execution_adapter import ExecutionMaterials
from bluefish_agent.business.feishu.task_router import TaskRouter
from bluefish_agent.business.feishu.message_classifier import MessageClassifier
from bluefish_agent.execution_materials import checkpoint,material_need,restore
from bluefish_agent.task_context import context,prepare_inputs

URL='https://example.feishu.cn/docx/Verified123'
CONTENT='云小栈 V2.0 接口说明。鉴权方式使用请求头。请求参数包含名称。错误码有明确含义。'


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.sent={};self.actions=[];self.read_error=None;self.visible=True;self.grants=set();self.members=[];self.applies=0;self.adds=0
        def send(peer,text,key):
            if key in self.sent:
                self.assertEqual(self.sent[key][:2],(peer,text))
            self.sent[key]=(peer,text,{'message_id':'om_'+key,'chat_id':'oc_owner'})
            return self.sent[key][2]
        self.cli=SimpleNamespace(account=lambda:('acct','本人'))
        (self.root/'reader').mkdir()
        self.inbox=PersonalInbox(SimpleNamespace(root=self.root/'reader',cli=self.cli),SimpleNamespace(send=send))
        store=JobStore(self.root/'jobs');self.workspaces=self.root/'workspaces'
        self.core=AssistantCore(store,Conversations(store,self.workspaces));self.core.register('dsh_desktop',object())
        self.agent=FeishuAgent(self.inbox,self.core)
        self.api=SimpleNamespace(can=lambda u,a:self.visible if a=='view' else True,members=lambda u:self.members,
            apply_view=self.apply,grant_view=self.grant,catalog_page=lambda *args:{'items':[]})
        self.materials=MaterialService(self.inbox,self.api)
        self.tools=SimpleNamespace(materials=self.materials,owner_id=lambda:'ou_owner',share_allowed=lambda peer,urls:peer=='ou_owner' or all((peer,u) in self.grants for u in urls),
            read_doc=self.read,search_docs=lambda q,d:{'url':URL},search_local=lambda q,d:{'matches':[]},responsible_allowed=lambda n,d:True,resolve_person=lambda n:('ou_provider','oc_provider'))
        self.permissions=PermissionService(self.inbox,self.api,self.tools);self.tools.permissions=self.permissions
        self.c=FeishuCoordinator(self.inbox,self.tools,lambda data:self.actions.pop(0),self.agent.delegate_computer)
        self.agent.coordinator=self.c;self.c.execution_materials=ExecutionMaterials(self.core,self.materials,self.root/'materials')

    def apply(self,url):self.applies+=1;return {'ok':True}
    def grant(self,url,peer):
        self.adds+=1;self.members.append({'member_id':peer,'member_type':'openid','perm':'view'});return {'ok':True}
    def read(self,url,data):
        if self.read_error:raise self.read_error
        return {'url':url,'content':CONTENT}

    def task(self,content='找云小栈 V2.0 文档',peer='ou_owner'):
        mid='om_request_'+str(time.time_ns())
        self.inbox.ingest('acct',{'peer':peer,'chat':'oc_owner','since':0},[{'message_id':mid,'sender':{'id':peer},'create_time':time.time(),'msg_type':'text','content':'/任务 '+content}])
        with self.inbox.db() as db:task=dict(db.execute('SELECT * FROM tasks WHERE message_id=?',(mid,)).fetchone())
        self.c.accept('acct',task);return task['task_id']

    def plan(self,task):
        with self.inbox.db() as db:r=db.execute('SELECT state,data FROM agent_plans WHERE task=?',(task,)).fetchone()
        return r[0],json.loads(r[1])

    def finish_action(self):return {'action':'finish','urls':[URL],'verification':[{'url':URL,'quote':'云小栈 V2.0 接口说明','version':'V2.0'}]}

    def reply_authorized(self,task):
        self.c.receive('acct',{'peer':'ou_owner','chat':'oc_owner'},[{'message_id':'om_auth_'+str(time.time_ns()),'sender':{'id':'ou_owner'},'create_time':time.time()+1,'content':'[任务:'+task[:8]+'] 已授权'}])

    def test_accessible_document_is_verified_and_delivered_without_dsh(self):
        task=self.task();self.actions=[{'action':'read_doc','url':URL},self.finish_action()]
        self.c.advance();self.c.advance()
        self.assertEqual(self.plan(task)[0],'completed');self.assertEqual(self.core.store.list(),[])
        self.assertTrue(any(URL in text for _,text,_ in self.sent.values()))

    def test_explicit_link_request_does_not_attach_to_unrelated_waits(self):
        classifier=MessageClassifier()
        waiting=[{'task_id':'a'*32,'relation':'requester','state':'waiting_permission','goal':'找旧文档'},
                 {'task_id':'b'*32,'relation':'requester','state':'needs_clarification','goal':'找测试文档'}]
        for instruction in ('总结下文件内容','你能读这个链接吗？','补充一句话“收到”'):
            self.assertEqual(classifier.classify(URL+instruction,waiting,{})['action'],'new_task')
        self.assertEqual(classifier.classify(URL+'总结下文件内容',waiting,{},explicit='a'*32)['action'],'reply')

    def test_replacement_material_clears_old_permission_resume(self):
        task=self.task();_,data=self.plan(task)
        data['wait']={'peer':'ou_owner','chat':'oc_owner','since':time.time()-10}
        data['permission_wait']={'url':URL,'resume_action':{'action':'read_doc','url':URL}}
        self.c.save('acct',task,'waiting_permission',data)
        replacement='https://example.feishu.cn/wiki/NewMaterial'
        self.c.receive('acct',{'peer':'ou_owner','chat':'oc_owner'},[{'message_id':'om_new_material','sender':{'id':'ou_owner'},'create_time':time.time()+1,'content':'[任务:'+task[:8]+'] '+replacement}])
        self.assertEqual(self.plan(task)[0],'resuming');self.assertNotIn('permission_wait',self.plan(task)[1])

    def test_cloud_edit_does_not_silently_search_or_delegate(self):
        task=self.task('在需求分析文档上补充一句话')
        self.c.advance()
        self.assertEqual(self.plan(task)[0],'needs_attention')
        self.assertTrue(any('尚未接入云文档在线编辑' in text for _,text,_ in self.sent.values()))

    def test_title_only_candidate_prompts_after_one_read(self):
        task=self.task();reads=[]
        def empty_doc(url,data):reads.append(url);return {'url':url,'content':'# 产品说明 PRD'}
        self.tools.read_doc=empty_doc
        self.actions=[{'action':'read_doc','url':URL}];self.c.advance()
        state,data=self.plan(task)
        self.assertEqual(state,'needs_clarification');self.assertNotIn(URL,data['checked'])
        self.assertEqual(len(reads),1)
        self.assertTrue(any('只有标题' in text and URL in text for _,text,_ in self.sent.values()))

    def test_old_title_only_check_cannot_be_delivered_as_verified(self):
        task=self.task();_,data=self.plan(task)
        data['checked']=[URL];data['steps']=[{'tool':'read_doc','argument':URL,'result':{'content':'# 云小栈 V2.0 接口说明'}}]
        self.c.save('acct',task,'searching',data);self.actions=[self.finish_action()];self.c.advance()
        self.assertEqual(self.plan(task)[0],'needs_clarification')

    def test_requester_can_confirm_empty_candidate_without_claiming_body_verified(self):
        task=self.task();self.tools.read_doc=lambda u,d:{'content':'# 产品说明 PRD'}
        self.actions=[{'action':'read_doc','url':URL}];self.c.advance()
        router=TaskRouter(self.inbox,self.c,self.core,MessageClassifier())
        message={'message_id':'om_confirm','sender':{'id':'ou_owner'},'create_time':time.time()+1,'msg_type':'text','content':'就是这份'}
        router.capture('acct',{'peer':'ou_owner','chat':'oc_owner','since':0},[message]);router.process_once();self.c.advance()
        state,data=self.plan(task)
        self.assertEqual(state,'completed');self.assertEqual(data['delivery_evidence'],'requester_confirmed_locator_only')
        self.assertNotIn(URL,data['checked'])
        self.assertTrue(any('正文没有实质内容' in text for _,text,_ in self.sent.values()))

    def test_confirming_empty_material_does_not_complete_computer_task(self):
        task=self.task('找接口资料并编写客户端');self.tools.read_doc=lambda u,d:{'content':'# 接口说明'}
        self.actions=[{'action':'read_doc','url':URL}];self.c.advance()
        router=TaskRouter(self.inbox,self.c,self.core,MessageClassifier())
        message={'message_id':'om_confirm_material','sender':{'id':'ou_owner'},'create_time':time.time()+1,'msg_type':'text','content':'就是这份'}
        router.capture('acct',{'peer':'ou_owner','chat':'oc_owner','since':0},[message]);router.process_once()
        self.assertEqual(self.plan(task)[0],'needs_clarification')
        self.assertFalse(self.plan(task)[1].get('confirmed_candidate'))

    def test_repeated_same_search_stops_before_third_api_call(self):
        task=self.task();calls=[]
        self.tools.search_docs=lambda q,d:calls.append(q) or {'matches':[]}
        self.actions=[{'action':'search_docs','query':'产品PRD'} for _ in range(3)]
        for _ in range(3):self.c.advance()
        self.assertEqual(len(calls),2);self.assertEqual(self.plan(task)[0],'needs_clarification')

    def test_explicit_edit_can_request_edit_permission_then_resume(self):
        from bluefish_agent.business.feishu.document_editor import EditingPermissionRequired
        task=self.task('在'+URL+'加一句话：收到');applications=[]
        def denied(*args):raise EditingPermissionRequired('view only')
        self.tools.editor=SimpleNamespace(edit=denied)
        self.tools.resources=SimpleNamespace(apply_edit=lambda url:applications.append(url) or {'ok':True})
        self.actions=[{'action':'edit_block','url':URL,'block_id':'b','text':'原文收到'}]
        self.c.advance();self.assertEqual(self.plan(task)[0],'waiting_permission')
        self.assertEqual(self.plan(task)[1]['permission_wait']['purpose'],'edit');self.assertEqual(applications,[URL])
        self.tools.editor.edit=lambda *args:{'url':URL}
        self.reply_authorized(task);self.c.advance();self.assertEqual(self.plan(task)[0],'completed')

    def test_flat_cli_wiki_result_is_resolved(self):
        api=ResourceAPI(SimpleNamespace(_execute=lambda args:{'data':{'obj_type':'docx','obj_token':'ActualDoc'}}))
        self.assertEqual(api.target('https://example.feishu.cn/wiki/Node'),('docx','ActualDoc'))

    def test_add_sentence_is_explicit_link_task(self):
        self.assertEqual(MessageClassifier().classify(URL+'再这个文档里面加一句话“收到”',[],{})['action'],'new_task')

    def test_permission_approval_is_re_read_and_deduplicated(self):
        task=self.task();self.visible=False;self.read_error=APIError('拒绝','403','permission_denied')
        self.actions=[{'action':'read_doc','url':URL}];self.c.advance()
        self.assertEqual(self.plan(task)[0],'waiting_permission');self.assertEqual(self.applies,1)
        self.reply_authorized(task);self.c.advance()
        self.assertEqual(self.plan(task)[0],'waiting_permission');self.assertEqual(self.applies,1)
        self.visible=True;self.read_error=None;self.reply_authorized(task);self.c.advance()
        self.assertEqual(self.plan(task)[0],'searching');self.assertIn(URL,self.plan(task)[1]['checked'])
        self.actions=[self.finish_action()];self.c.advance();self.assertEqual(self.plan(task)[0],'completed')

    def test_unresolvable_wiki_asks_provider_without_claiming_platform_application(self):
        task=self.task();self.read_error=APIError('denied','131006','permission_denied')
        def denied(*args):raise APIError('denied','131006','permission_denied')
        self.api.target=denied;self.api.can=denied
        url='https://example.feishu.cn/wiki/PrivateNode'
        self.actions=[{'action':'read_doc','url':url}];self.c.advance()
        state,data=self.plan(task)
        self.assertEqual(state,'waiting_permission');self.assertEqual(self.applies,0)
        self.assertFalse(data['permission_wait']['outcome']['application_submitted'])
        self.assertTrue(any('未能提交平台权限申请' in text for _,text,_ in self.sent.values()))

    def test_blocked_notification_failure_does_not_crash_coordinator(self):
        task=self.task();_,data=self.plan(task);data['error']='read failed'
        def failed(*args):raise ReadError('send failed')
        self.inbox.sender.send=failed
        self.c.report_blocked('acct',task,data,'paused')
        state,data=self.plan(task)
        self.assertEqual(state,'needs_attention');self.assertEqual(data['notification_error'],'ReadError')

    def test_document_named_test_is_a_locator_not_test_execution(self):
        from bluefish_agent.business.feishu.document_quality import locator_goal
        self.assertTrue(locator_goal('找一下叫做测试的文件'))
        self.assertFalse(locator_goal('找文档并编写代码运行测试'))

    def test_missing_api_scope_does_not_request_document_permission(self):
        task=self.task();self.visible=False;self.read_error=APIError('缺权限','999','forbidden',['docs:doc:readonly'])
        self.actions=[{'action':'read_doc','url':URL}];self.c.advance();self.c.resume_attention()
        self.assertEqual(self.plan(task)[0],'needs_attention');self.assertEqual(self.applies,0)

    def test_same_file_permission_request_is_shared_across_tasks(self):
        first=self.task();second=self.task('找云小栈同一份文档');self.visible=False;self.read_error=APIError('拒绝','403','permission_denied')
        self.actions=[{'action':'read_doc','url':URL},{'action':'read_doc','url':URL}]
        self.c.advance();self.c.advance()
        self.assertEqual(self.applies,1);self.assertEqual(len(self.sent),1)
        self.visible=True;self.read_error=None;self.reply_authorized(first)
        self.assertEqual(self.plan(second)[0],'resuming')
        self.c.advance();self.c.advance()
        self.assertEqual(self.plan(first)[0],'searching');self.assertEqual(self.plan(second)[0],'searching')

    def test_deleted_document_does_not_request_permission(self):
        task=self.task();self.read_error=APIError('不存在','404','not_found')
        self.actions=[{'action':'read_doc','url':URL}];self.c.advance()
        self.assertEqual(self.plan(task)[1]['read_failure']['category'],'missing_resource');self.assertEqual(self.applies,0)

    def test_business_consent_and_acl_are_independent(self):
        result=self.permissions.ensure_delivery('acct',URL,'ou_peer')
        self.assertEqual(result['state'],'consent_required');self.assertEqual(self.adds,0)
        self.grants.add(('ou_peer',URL))
        self.assertEqual(self.permissions.ensure_delivery('acct',URL,'ou_peer')['state'],'ready')
        self.assertEqual(self.adds,1)
        self.assertEqual(self.permissions.ensure_delivery('acct',URL,'ou_peer')['state'],'ready');self.assertEqual(self.adds,1)

    def test_unknown_acl_write_is_not_retried_after_restart(self):
        self.grants.add(('ou_peer',URL))
        calls=[]
        def uncertain(url,peer):calls.append(1);raise TimeoutError()
        self.api.grant_view=uncertain
        self.permissions.ensure_delivery('acct',URL,'ou_peer')
        restarted=PermissionService(self.inbox,self.api,self.tools)
        restarted.ensure_delivery('acct',URL,'ou_peer')
        self.assertEqual(len(calls),1)

    def test_same_document_link_query_does_not_duplicate_permission_application(self):
        self.visible=False;error=APIError('denied','403','forbidden')
        self.permissions.needs_read('acct',URL,{},error)
        self.permissions.needs_read('acct',URL+'?from=chat',{},error)
        self.assertEqual(self.applies,1)

    def test_acl_grant_is_verified_not_assumed_success(self):
        self.grants.add(('ou_peer',URL));self.api.grant_view=lambda u,p:{'ok':True}
        self.assertEqual(self.permissions.ensure_delivery('acct',URL,'ou_peer')['state'],'owner_required')

    def test_documented_no_share_error_requests_owner_instead_of_repeating(self):
        self.grants.add(('ou_peer',URL))
        def deny(url):raise APIError('no share permission','1063004','unknown')
        self.api.members=deny
        self.assertEqual(self.permissions.ensure_delivery('acct',URL,'ou_peer')['state'],'owner_required')
        self.assertEqual(self.adds,0)

    def test_dsh_missing_materials_resumes_same_logical_task_and_files(self):
        task=self.task('编写云小栈接口客户端');self.actions=[{'action':'computer'}];self.c.advance()
        job=self.core.store.claim();workspace=self.workspaces/job['id'];workspace.mkdir(parents=True)
        (workspace/'client.py').write_text('API_FRAMEWORK = True',encoding='utf-8')
        need={'description':'云小栈 V2.0 接口说明','must_include':['鉴权方式','请求参数','错误码'],'resume_at':'补齐鉴权并测试','progress':'已完成接口框架'}
        checkpoint(self.core.store,job,workspace,need)
        self.core.store.finish(job['id'],'partial','已完成接口框架')
        asyncio.run(self.agent.deliver_once())
        self.assertEqual(self.plan(task)[0],'searching');self.assertEqual(self.core.store.list()[0]['state'],'partial')
        self.assertFalse(any('未完成' in text for _,text,_ in self.sent.values()))
        self.actions=[{'action':'read_doc','url':URL},self.finish_action()];self.c.advance();self.c.advance()
        self.assertEqual(self.plan(task)[0],'delegated')
        resumed=self.core.store.claim();self.assertNotEqual(resumed['id'],job['id'])
        self.assertEqual(context(self.core.store,resumed['id'])['parent_id'],job['id'])
        target=self.workspaces/resumed['id'];target.mkdir(parents=True)
        inputs=prepare_inputs(self.core.store,resumed,target,self.workspaces)
        self.assertEqual((target/'client.py').read_text(encoding='utf-8'),'API_FRAMEWORK = True')
        self.assertTrue(any('inputs' in entry for entry in inputs))
        self.assertTrue((target/'resume_progress.json').is_file())
        self.core.store.finish(resumed['id'],'completed','客户端完成')
        asyncio.run(self.agent.deliver_once());self.assertEqual(self.plan(task)[0],'completed')
        with self.inbox.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM tasks').fetchone()[0],1)

    def test_mismatched_material_does_not_resume_executor(self):
        task=self.task();state,data=self.plan(task)
        data['material_need']={'description':'V3.0 接口','must_include':['鉴权方式'],'progress':'框架已写','resume_at':'填参数'}
        data['material_request']=self.materials.request('acct',task,data['material_need'],'dsh','job')
        data['checked']=[URL];data['steps']=[{'tool':'read_doc','argument':URL,'result':{'content':CONTENT}}]
        self.c.save('acct',task,'searching',data);self.actions=[self.finish_action()];self.c.advance()
        self.assertEqual(self.plan(task)[0],'needs_clarification');self.assertEqual(self.core.store.list(),[])

    def test_completed_result_waits_for_consent_without_reexecuting(self):
        task=self.task('写代码',peer='ou_peer');self.actions=[{'action':'computer'}];self.c.advance()
        job=self.core.store.claim();self.core.store.finish(job['id'],'completed','写好了')
        _,data=self.plan(task);data['used_material_urls']=[URL];self.c.save('acct',task,'delegated',data)
        asyncio.run(self.agent.deliver_once());self.assertEqual(self.plan(task)[0],'needs_sharing')
        self.grants.add(('ou_peer',URL));_,data=self.plan(task);self.c.save('acct',task,'resuming',data)
        self.c.advance();self.assertEqual(self.plan(task)[0],'delegated')
        asyncio.run(self.agent.deliver_once());self.assertEqual(self.plan(task)[0],'completed')
        self.assertEqual(len(self.core.store.list()),1)

    def test_cancelled_material_task_does_not_resume(self):
        task=self.task();_,data=self.plan(task);self.c.save('acct',task,'cancelled',data)
        self.assertFalse(self.c.save('acct',task,'searching',data));self.assertFalse(self.c.advance())

    def test_catalog_is_account_scoped_and_queries_do_not_walk_files(self):
        self.materials.index('acct',URL,'云小栈','V2.0');self.materials.index('other','https://example.feishu.cn/docx/Other','云小栈','秘密')
        with patch.object(Path,'glob',side_effect=AssertionError('query scanned files')):
            rows=self.materials.search('acct','云小栈')
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['url'],URL)

    def test_catalog_cursor_survives_restart_and_only_reads_metadata(self):
        calls=[]
        def page(kind,space='',parent='',token=''):
            calls.append((kind,space,parent,token))
            if kind=='spaces':return {'items':[{'space_id':'space1'}]}
            return {'items':[{'node_token':'node1','title':'云小栈','has_child':False}]}
        self.api.catalog_page=page
        self.materials.tick();MaterialService(self.inbox,self.api).tick();self.materials.tick()
        self.assertEqual(len(calls),2);self.assertEqual(len(self.materials.search('acct','云小栈')),1)

    def test_wiki_grant_resolves_underlying_file_not_container(self):
        calls=[]
        def execute(args):
            calls.append(args)
            return {'data':{'node':{'obj_type':'docx','obj_token':'DocActual'}}}
        api=ResourceAPI(SimpleNamespace(_execute=execute))
        api.grant_view('https://example.feishu.cn/wiki/Node123','ou_peer')
        self.assertEqual(calls[-1][calls[-1].index('--type')+1],'docx')
        self.assertEqual(calls[-1][calls[-1].index('--token')+1],'DocActual')
        self.assertEqual(calls[-1][calls[-1].index('--perm')+1],'view');self.assertNotIn('--perm-type',calls[-1])

    def test_permission_message_has_to_match_unique_wait(self):
        classifier=MessageClassifier()
        one={'task_id':'a'*32,'goal':'找资料','relation':'requester','state':'waiting_permission'}
        two={**one,'task_id':'b'*32}
        self.assertEqual(classifier.classify('已授权',[one],{})['action'],'reply')
        self.assertEqual(classifier.classify('已授权',[one,two],{})['action'],'clarify')
        unrelated={**two,'state':'needs_clarification'}
        self.assertEqual(classifier.classify('已授权',[one,unrelated],{})['task_id'],one['task_id'])

    def test_text_attachment_attaches_to_existing_task_and_scope(self):
        task=self.task();router=TaskRouter(self.inbox,self.c,self.core,MessageClassifier())
        raw='云小栈 V2.0 鉴权方式 请求参数 错误码'.encode();path=self.root/'file.txt';path.write_bytes(raw)
        self.inbox.reader.download=lambda *args:{'path':str(path),'size':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
        message={'message_id':'om_attachment','sender':{'id':'ou_owner'},'create_time':time.time()+1,'msg_type':'file','content':json.dumps({'file_key':'file_actual','file_name':'接口说明.txt'})}
        router.capture('acct',{'peer':'ou_owner','chat':'oc_owner','since':0},[message]);router.process_once()
        _,data=self.plan(task);self.assertIn('attachment:om_attachment',data['checked']);self.assertEqual(len(data['prepared_input_ids']),1)
        with self.inbox.db() as db:self.assertEqual(db.execute('SELECT count(*) FROM tasks').fetchone()[0],1)

    def test_ambiguous_attachment_is_not_downloaded(self):
        self.task('找接口说明');self.task('整理报告');router=TaskRouter(self.inbox,self.c,self.core,MessageClassifier())
        self.inbox.reader.download=lambda *args:self.fail('ambiguous file must not download')
        message={'message_id':'om_ambiguous','sender':{'id':'ou_owner'},'create_time':time.time()+1,'msg_type':'file','content':json.dumps({'file_key':'file_actual','file_name':'说明.txt'})}
        router.capture('acct',{'peer':'ou_owner','chat':'oc_owner','since':0},[message]);router.process_once()
        self.assertTrue(any('哪项任务' in text for _,text,_ in self.sent.values()))

    def test_invalid_checkpoint_contract_is_rejected(self):
        with self.assertRaises(ValueError):material_need({'status':'needs_materials','completed':False,'material_request':{'description':'资料'}})

    def test_tampered_checkpoint_stops_restore(self):
        job=self.core.submit('scope','checkpoint-test','编写代码',origin='feishu');workspace=self.workspaces/job['id'];workspace.mkdir(parents=True)
        (workspace/'code.py').write_text('pass',encoding='utf-8')
        checkpoint(self.core.store,job,workspace,{'description':'接口','must_include':[],'resume_at':'继续','progress':'已写'})
        (self.core.store.directory/'checkpoints'/job['id']/'code.py').write_text('tampered',encoding='utf-8')
        target=self.root/'restore';target.mkdir()
        with self.assertRaises(ValueError):restore(self.core.store,job['id'],target)
