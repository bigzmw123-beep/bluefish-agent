"""Versioned host patches, compiled and backed up before replacement. No backend control."""
import argparse,py_compile,shutil,time
from pathlib import Path

MEMORY_METHOD='''
    @Tool('bluefish_grounded_recall',description='管理员私聊问具体历史事实而候选资料无法直接回答时使用：按当前问题查记忆，逐条核对引文存在和会话归属。相关片段不等于答案；返回无依据时如实说明。只读，不发布或发消息。',platforms='qq',timeout_ms=120000,parameters={'type':'object','properties':{'query':{'type':'string'},'source':{'type':'string'}},'required':['query'],'additionalProperties':False})
    async def grounded_recall(self,query='',source='auto',stream_id='',**kwargs):
        from bluefish_agent.grounding import GROUNDING_PROMPT,documents_from_result,verify
        from bluefish_agent.validation import generate_validated,OutputRejected
        if not stream_id or stream_id!=await self.owner_scope():return {'success':False,'error':'仅管理员私聊可查证历史细节'}
        if not 1<=len(query)<=300:return {'success':False,'error':'问题须为1至300字'}
        try:
            await self.sync_activity(stream_id)
            records=await asyncio.to_thread(self.library.search,stream_id,source,query,'','',6)
            if not records.get('success'):return {'success':False,'error':'资料读取未成功，不代表历史事实不存在'}
            documents=documents_from_result(records,stream_id)
            if not documents:return {'success':True,'answerable':False,'citations':[],'note':'本次未读到可用资料，不代表事情没有发生'}
            async def generate(errors):
                prompt=GROUNDING_PROMPT+('\\n上次输出未通过校验：'+','.join(errors) if errors else '')
                result=await self.ctx.llm.generate(prompt=[{'role':'system','content':prompt},{'role':'user','content':json.dumps({'question':query,'documents':documents},ensure_ascii=False)}],task_name='memory',max_tokens=1800,temperature=0)
                if not result.get('success'):raise ConnectionError('grounding_generation_failed')
                return result.get('response','')
            result=await generate_validated(generate,lambda raw:verify(raw,documents,stream_id),max_attempts=2,timeout=45)
            return {'success':True,**result.value,'generation_attempts':result.attempts,'repair_errors':list(result.errors)}
        except OutputRejected as error:return {'success':False,'answerable':False,'citations':[],'error':'输出未通过证据校验，不据此补编答案','validation_errors':list(error.errors)}
        except Exception:return {'success':False,'error':'查证未完成，不代表不存在；请保留不确定性'}
'''

EXECUTOR_METHOD='''
    @Tool('bluefish_execute_request',description='可靠执行管理员当前私聊的软件操作请求。直接读取Host原始消息，不接收模型改写的请求；先校验整份计划、参数和指定原文，格式失败最多修复一次，再逐步持久化执行。复杂多步操作优先使用；缺少真实编号会澄清；结果未知不自动重复发送。',platforms='qq',timeout_ms=240000,parameters={'type':'object','properties':{},'additionalProperties':False})
    async def execute_request(self,stream_id='',**kwargs):
        import hashlib,tomllib
        from bluefish_agent.execution import RequestExecutor
        from bluefish_agent.planning import current_request
        try:
            owner_id=str(tomllib.loads((ROOT/'BlueFish/plugins/bluefish_skills/config.toml').read_text('utf-8'))['plugin']['owner_qq'])
            async def authorized(scope,operation='',arguments=None):
                owner=await self.ctx.chat.get_stream_by_user_id(owner_id,'qq')
                return bool(self.config.plugin.enabled and owner and owner.get('platform')=='qq' and not owner.get('is_group_session') and str(owner.get('user_id'))==owner_id and str(owner.get('stream_id') or owner.get('session_id') or '')==scope)
            if not await authorized(stream_id):return {'success':False,'error':'仅管理员真实私聊可使用当前请求执行器'}
            bot_id=str(tomllib.loads((ROOT/'BlueFish/config/bot_config.toml').read_text('utf-8'))['bot']['qq_account'])
            current=await current_request(self.ctx,stream_id,bot_id)
            request_id=current['message_id'] or str(current['stamp'])+':'+hashlib.sha256(current['text'].encode()).hexdigest()
            if not hasattr(self,'request_executor'):
                async def generate(messages):
                    result=await self.ctx.llm.generate(prompt=messages,task_name='memory',max_tokens=1400,temperature=0)
                    if not result.get('success'):raise ConnectionError('request_planning_failed')
                    return result.get('response','')
                from jsonschema import validate,ValidationError
                def arguments(value,schema):
                    try:validate(value,schema)
                    except ValidationError:raise ValueError('invalid_arguments') from None
                self.request_executor=RequestExecutor(self.ctx.paths.data_dir/'requests',self.catalogue,generate,self.execute,authorized,arguments,getattr(self,'tracer',None))
            return await self.request_executor.run(stream_id,request_id,current['text'])
        except Exception as error:return {'success':False,'error':type(error).__name__,'note':'请求未确认完成，不声称已执行；不要重复提交结果未知的写入'}
'''

def install(root):
    root=Path(root);backup=root/'backups/engineering'/('reliability-v3-'+time.strftime('%Y%m%d-%H%M%S'));files={}
    memory=root/'BlueFish/plugins/bluefish_memory/plugin.py';text=memory.read_text('utf-8')
    if 'async def grounded_recall(' not in text:
        marker='\ndef create_plugin():';assert marker in text;text=text.replace(marker,'\n'+MEMORY_METHOD+marker)
    files[memory]=text
    software=root/'BlueFish/plugins/bluefish_software/plugin.py';text=software.read_text('utf-8')
    if 'async def execute_request(' not in text:
        marker='\ndef create_plugin():';assert marker in text;text=text.replace(marker,'\n'+EXECUTOR_METHOD+marker)
    files[software]=text
    for name,method,operation in [('bluefish_skills','qzone_draft','bluefish_qzone_draft'),('bluefish_social','interact','bluefish_qzone_interact'),('bluefish_voice','speak','bluefish_speak')]:
        path=root/'BlueFish/plugins'/name/'plugin.py';text=path.read_text('utf-8')
        marker=f'    async def {method}(';start=text.index(marker);end=text.index('\n',start)
        if 'protect_local_request' not in text[start:end+900]:
            guard="\n        from bluefish_agent.planning import protect_local_request\n        try:\n            _verbatim = await protect_local_request(self.ctx,stream_id,'"+operation+"',{'text':text},Path(__file__).resolve().parents[2]/'config/bot_config.toml')\n        except ValueError as error:return {'success':False,'error':'原文/请求校验未通过：'+str(error),'dispatched':False}\n"
            text=text[:end]+guard+text[end:]
            if name=='bluefish_skills':text=text.replace("draft = {'text': text.strip(),", "draft = {'text': text if _verbatim else text.strip(),")
            if name=='bluefish_social':text=text.replace("client.interact,post,action,text.strip(),comment", "client.interact,post,action,text if _verbatim else text.strip(),comment")
        files[path]=text
    panel=root/'app/panel/server.py';text=panel.read_text('utf-8')
    if 'from bluefish_agent.evaluation_web import register' not in text:
        marker='    app=web.Application(middlewares=[guard],client_max_size=512*1024)';assert marker in text
        text=text.replace(marker,marker+'\n    from bluefish_agent.evaluation_web import register\n    register(app,root)')
    if "requests/plans.sqlite3" not in text:
        marker="root/'BlueFish/data/plugins/local.bluefish-software/reviews/tasks.sqlite3']:"
        assert marker in text
        text=text.replace(marker,"root/'BlueFish/data/plugins/local.bluefish-software/reviews/tasks.sqlite3',root/'BlueFish/data/plugins/local.bluefish-software/requests/plans.sqlite3',root/'BlueFish/data/plugins/local.bluefish-software/requests/calls.sqlite3']:")
        text=text.replace("'source':'demo' if 'demo' in str(path) else 'game-review'", "'source':'demo' if 'demo' in str(path) else 'request-'+path.stem if path.parent.name=='requests' else 'game-review'")
    files[panel]=text
    for path,text in files.items():
        target=backup/path.relative_to(root);target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(path,target)
        temp=target.with_suffix('.validate.py');temp.write_text(text,'utf-8');py_compile.compile(str(temp),doraise=True)
    for path,text in files.items():path.write_text(text,'utf-8')
    print('Installed request guards, evidence tool and local review route. Backup:',backup)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);args=p.parse_args();install(args.root)
