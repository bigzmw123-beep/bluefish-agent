"""SDK-level assistant checks with mocked chat/provider endpoints; no live sends."""
import argparse,asyncio,hashlib,importlib.util,json,sys,tempfile,time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock
from bluefish_agent.assistant import JobStore,artifacts_in

async def run(root):
    assert 'llm.generate' in json.loads((Path(root)/'BlueFish/plugins/bluefish_assistant/_manifest.json').read_text('utf-8'))['capabilities']
    source=Path(root)/'BlueFish/plugins/bluefish_assistant/plugin.py';spec=importlib.util.spec_from_file_location('assistant_verified',source);module=importlib.util.module_from_spec(spec);sys.modules[spec.name]=module;spec.loader.exec_module(module)
    checks=[]
    def check(name,ok):
        checks.append({'name':name,'passed':bool(ok)})
        if not ok:raise AssertionError(name)
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory);module.ROOT=root;plugin=module.create_plugin();plugin.set_plugin_config({'plugin':{'config_version':'1.0.0','enabled':True,'desktop_runtime':False,'owner_chat_channel':False}})
        plugin.owner_id='owner';plugin.bot_id='fish';plugin.store=JobStore(root/'data');plugin.workspaces=root/'workspaces';plugin.workspaces.mkdir();plugin.last_ping=0
        plugin._ctx=SimpleNamespace(chat=SimpleNamespace(get_stream_by_user_id=AsyncMock(return_value={'platform':'qq','user_id':'owner','stream_id':'s'})),message=SimpleNamespace(get_recent=AsyncMock(return_value=[{'user_id':'owner','message_id':'native-id','stream_id':'s','timestamp':time.time(),'processed_plain_text':'/任务 原始任务，不允许模型替换'}])),send=SimpleNamespace(text=AsyncMock(return_value={'sent':True,'message_id':'synthetic-receipt'})),api=SimpleNamespace(call=AsyncMock(return_value={'status':'ok','retcode':0})),logger=SimpleNamespace(warning=Mock()))
        denied=await plugin.task_tool(action='create',stream_id='group');check('group_and_other_scope_denied',not denied['success'] and not plugin.store.list())
        created=await plugin.task_tool(action='create',title='short',stream_id='s',task='模型偷偷替换')
        check('host_original_message_used',created['job']['task']=='原始任务，不允许模型替换')
        again=await plugin.task_tool(action='create',stream_id='s');check('same_native_message_deduplicates',again['job']['id']==created['job']['id'] and len(plugin.store.list())==1)
        try:await plugin.operate('create',task='test',stream_id='s',api=True)
        except ValueError:rejected=True
        else:rejected=False
        check('external_create_requires_idempotency_key',rejected)
        command_message={'message_id':'command-id','timestamp':time.time()}
        result=await plugin.command(stream_id='s',platform='qq',user_id='owner',matched_groups={'computer_command':'/任务 第二个任务'},message=command_message)
        check('command_native_identity_enqueues',result[0] and len(plugin.store.list())==2)
        await plugin.command(stream_id='s',platform='qq',user_id='owner',matched_groups={'computer_command':'/任务 第二个任务'},message=command_message)
        check('duplicate_command_no_second_job',len(plugin.store.list())==2)
        check('quoted_fullwidth_command_normalized',plugin.normalize_command('「／任务 第三个任务」')=='/任务 第三个任务')
        plugin.ctx.message.get_recent.return_value=[{'user_id':'owner','message_id':'caught-native-id','timestamp':time.time(),'processed_plain_text':'「/任务 第三个任务」'}]
        await plugin.catch_up()
        check('latest_quoted_native_task_caught_up',len(plugin.store.list())==3)
        await plugin.catch_up()
        check('catchup_native_id_deduplicates',len(plugin.store.list())==3)
        job=plugin.store.claim();out=plugin.workspaces/job['id']/'outputs';out.mkdir(parents=True);(out/'result.md').write_text('Synthetic result')
        plugin.store.finish(job['id'],'completed','Synthetic result',artifacts=artifacts_in(out.parent))
        notifications=asyncio.create_task(plugin.notifications())
        for _ in range(100):
            if plugin.store.event_counts().get('pending',0)==0 and plugin.store.event_counts().get('sending',0)==0:break
            await asyncio.sleep(.02)
        notifications.cancel();await asyncio.gather(notifications,return_exceptions=True)
        check('progress_and_result_sent_to_owner_scope',plugin.ctx.send.text.await_count>=3 and all(c.args[1]=='s' for c in plugin.ctx.send.text.await_args_list))
        check('artifact_upload_uses_bound_owner',plugin.ctx.api.call.await_count==1 and plugin.ctx.api.call.await_args.kwargs['params']['user_id']=='owner')
        count=plugin.ctx.send.text.await_count;notifications=asyncio.create_task(plugin.notifications());await asyncio.sleep(.1);notifications.cancel();await asyncio.gather(notifications,return_exceptions=True)
        check('delivered_notifications_not_replayed',plugin.ctx.send.text.await_count==count)
        parent=plugin.store.list('s')[-1]
        child=await plugin.operate('followup',task='revise',stream_id='s',api=True,request_key='revision-key',parent_id=parent['id'])
        duplicate=await plugin.operate('followup',task='revise',stream_id='s',api=True,request_key='revision-key')
        check('followup_keeps_parent_identity',plugin.store.conversation(child['job']['id'],'s')['context']['parent_id']==parent['id'])
        check('followup_replay_not_bound_to_itself',duplicate['job']['id']==child['job']['id'])
        plugin.set_plugin_config({'plugin':{'config_version':'1.0.0','enabled':True,'desktop_runtime':True,'owner_chat_channel':True}})
        from bluefish_agent.assistant_core import AssistantCore
        from bluefish_agent.shared_sessions import Conversations
        plugin.conversations=Conversations(plugin.store,plugin.workspaces)
        plugin.core=AssistantCore(plugin.store,plugin.conversations)
        plugin.core.register('dsh_desktop',SimpleNamespace(run_job=AsyncMock(),stop=AsyncMock()))
        from bluefish_agent.task_boundary import TaskBoundary
        plugin.task_boundary=TaskBoundary(plugin.core.projects)
        routed_job=await plugin.operate('chat',task='core smoke test',stream_id='s',api=True,request_key='core-smoke')
        check('desktop_submission_uses_independent_core',plugin.store.conversation(routed_job['job']['id'],'s')['context']['executor']=='dsh_desktop')
        chat=plugin.conversations.active('s');execution=plugin.task_boundary.for_conversation(chat)
        check('execution_binding_does_not_select_daily_chat',execution['id']!=chat['id'] and plugin.conversations.active('s')['id']==chat['id'])
        from bluefish_agent.goals import Goals
        plugin.goals=Goals(plugin.core)
        goal=await plugin.operate('goal_create',stream_id='s',task='Synthetic goal',request_key='synthetic-goal',api=True)
        check('goal_api_saves_draft_without_dispatch',goal['goal']['state']=='draft' and not goal['goal']['steps'])
        repeated=await plugin.operate('goal_create',stream_id='s',task='Synthetic goal',request_key='synthetic-goal',api=True)
        check('goal_api_native_key_deduplicates',repeated['goal']['id']==goal['goal']['id'])
        denied=await plugin.operate('goal_status',stream_id='other',goal_id=goal['goal']['id'])
        check('goal_api_denies_other_scope',denied['success'] is False)
        plugin.memory_store=SimpleNamespace(capture_qq=Mock())
        incoming={'platform':'qq','message_id':'original-native-channel','session_id':'s','processed_plain_text':'你在干嘛','message_info':{'user_info':{'user_id':'owner'},'group_info':None}}
        routed=await plugin.route_owner_message(message=incoming)
        check('owner_chat_preserves_original_and_routes_narrow_command',routed['modified_kwargs']['message']['processed_plain_text']=='/__bluefish_channel__ 你在干嘛' and incoming['processed_plain_text']=='你在干嘛')
        group={**incoming,'message_info':{'user_info':{'user_id':'owner'},'group_info':{'group_id':'synthetic-group'}}}
        check('group_not_rewritten_as_owner_channel','modified_kwargs' not in await plugin.route_owner_message(message=group))
        other={**incoming,'message_info':{'user_info':{'user_id':'other'},'group_info':None}}
        check('other_user_not_rewritten_as_owner_channel','modified_kwargs' not in await plugin.route_owner_message(message=other))
        plugin.operate=AsyncMock(return_value={'success':True})
        await plugin.channel_message(stream_id='s',platform='qq',user_id='owner',matched_groups={'channel_text':'你在干嘛'},message=incoming)
        check('channel_uses_native_identity_and_exact_original_text',plugin.operate.await_args.kwargs['request_key']=='original-native-channel' and plugin.operate.await_args.kwargs['task']=='你在干嘛')


    return {'checks':checks,'passed':len(checks),'real_account_writes':0,'real_model_calls':0}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--output',default='artifacts/assistant-host.json');args=p.parse_args();report=asyncio.run(run(args.root));path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,indent=2),'utf-8');print(json.dumps({'passed':report['passed'],'real_account_writes':0}))
