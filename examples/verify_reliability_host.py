"""Load installed plugin classes; every message/model/provider endpoint is mocked."""
import argparse,asyncio,importlib.util,json,sys,time,tempfile,tomllib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,Mock
from bluefish_agent.grounding import documents_from_result

def load(root,name):
    path=root/'BlueFish/plugins'/name/'plugin.py';key='verified_'+name
    spec=importlib.util.spec_from_file_location(key,path,submodule_search_locations=[str(path.parent)]);module=importlib.util.module_from_spec(spec);sys.modules[key]=module;spec.loader.exec_module(module);return module

async def run(root):
    root=Path(root);checks=[]
    def check(name,passed):
        checks.append({'check':name,'passed':bool(passed)})
        if not passed:raise AssertionError(name)
    for name,method,arguments in [('bluefish_skills','qzone_draft',{}),('bluefish_social','interact',{'post_ref':'synthetic','action':'comment'}),('bluefish_voice','speak',{})]:
        module=load(root,name);plugin=module.create_plugin()
        context=SimpleNamespace(message=SimpleNamespace(get_recent=AsyncMock(return_value=[{'user_id':'synthetic-human','timestamp':time.time(),'stream_id':'s','processed_plain_text':'原文： 你好\n'}])),send=SimpleNamespace(custom=AsyncMock(return_value={'sent':True})),api=SimpleNamespace(call=AsyncMock()))
        plugin._ctx=context
        mismatch=await getattr(plugin,method)(text='擅自改写',stream_id='s',**arguments)
        check(name+'_rewrite_stops_before_send',mismatch.get('success') is False and mismatch.get('dispatched') is False and not context.send.custom.called and not context.api.call.called)
        if name=='bluefish_voice':
            module.synthesize_youthful=AsyncMock(return_value=b'synthetic-audio');plugin.last_sent={};plugin.audio_lock=asyncio.Lock()
        elif name=='bluefish_skills':
            plugin._owner=AsyncMock(return_value=True);plugin.publish_lock=asyncio.Lock();plugin._save_draft=Mock();plugin._publish=AsyncMock(return_value='QQ已确认发布')
        else:
            plugin.owner=AsyncMock(return_value=True);plugin.get_post=Mock(return_value={'comments':[]});provider=SimpleNamespace(interact=Mock());plugin.client=AsyncMock(return_value=provider);plugin.lock=asyncio.Lock();plugin.reserve=Mock(return_value='synthetic-receipt');plugin.finish=Mock()
        result=await getattr(plugin,method)(text=' 你好\n',stream_id='s',**arguments)
        check(name+'_valid_request_reaches_mock',result.get('success') is True)
        if name=='bluefish_skills':check('qzone_preserves_literal_bytes',plugin._save_draft.call_args.args[0]['text']==' 你好\n')
        if name=='bluefish_social':check('comment_preserves_literal_bytes',provider.interact.call_args.args[2]==' 你好\n')
    memory=load(root,'bluefish_memory').create_plugin();memory.owner_scope=AsyncMock(return_value='s');memory.sync_activity=AsyncMock()
    records={'success':True,'sources':[{'source':'games','records':[{'text':'肥鱼赢了两局，管理员赢了一局。'}]}]};memory.library=SimpleNamespace(search=Mock(return_value=records))
    docs=documents_from_result(records,'s');valid=json.dumps({'answerable':True,'citations':[{'source_id':docs[0]['id'],'quote':'肥鱼赢了两局'}]},ensure_ascii=False)
    model=AsyncMock(side_effect=[{'success':True,'response':valid.replace('两局','十局')},{'success':True,'response':valid}]);memory._ctx=SimpleNamespace(llm=SimpleNamespace(generate=model))
    result=await memory.grounded_recall(query='谁赢了几局',source='games',stream_id='s')
    check('grounding_repairs_fabricated_quote',result['success'] and result['generation_attempts']==2 and result['citations'][0]['quote']=='肥鱼赢了两局')
    denied=await memory.grounded_recall(query='谁赢了',stream_id='other')
    check('grounding_denies_other_scope',denied['success'] is False and model.await_count==2)
    hub=load(root,'bluefish_software').create_plugin();hub.set_plugin_config({'plugin':{'config_version':'1.0.0','enabled':True}})
    hub.catalogue=json.loads((root/'app/integrations/capabilities.json').read_text('utf-8'));owner=str(tomllib.loads((root/'BlueFish/plugins/bluefish_skills/config.toml').read_text('utf-8'))['plugin']['owner_qq'])
    plan=json.dumps({'decision':'execute','calls':[{'operation':'bluefish_speak','arguments':{'text':'你好'}}]},ensure_ascii=False)
    with tempfile.TemporaryDirectory() as directory:
        hub._ctx=SimpleNamespace(paths=SimpleNamespace(data_dir=Path(directory)),chat=SimpleNamespace(get_stream_by_user_id=AsyncMock(return_value={'platform':'qq','user_id':owner,'stream_id':'s'})),message=SimpleNamespace(get_recent=AsyncMock(return_value=[{'user_id':owner,'timestamp':time.time(),'message_id':'synthetic-id','stream_id':'s','processed_plain_text':'发语音，原文：你好'}])),llm=SimpleNamespace(generate=AsyncMock(side_effect=[{'success':True,'response':''},{'success':True,'response':plan}])))
        hub.execute=AsyncMock(return_value={'success':True})
        first=await hub.execute_request(stream_id='s');second=await hub.execute_request(stream_id='s')
        check('host_executor_repairs_before_dispatch',first.get('success') is True and first['generation_attempts']==2)
        check('host_executor_duplicate_invocation_no_resend',second.get('success') is True and hub.execute.await_count==1 and hub.ctx.llm.generate.await_count==2)
    return {'actual_installed_plugin_code':True,'real_account_writes':0,'real_model_calls':0,'checks':checks,'passed':len(checks)}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--output',default='artifacts/host-reliability.json');args=p.parse_args();result=asyncio.run(run(args.root));path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(result,indent=2),'utf-8');print(json.dumps({'passed':result['passed'],'real_account_writes':0}))
