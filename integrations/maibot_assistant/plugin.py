"""QQ task entry, DSH execution and owner-only progress/file receipts."""
from pathlib import Path
import asyncio,hashlib,importlib.util,json,os,time,tomllib
from maibot_sdk import API,Command,Field,MaiBotPlugin,PluginConfigBase,Tool,HookHandler
from bluefish_agent.assistant import JobStore,DshWorker,confined
from bluefish_agent.planning import current_request
from bluefish_agent.host import recent_messages
from maibot_sdk.types import HookMode,HookOrder
from bluefish_agent.shared_sessions import DesktopChannel,Conversations,SharedWorker,BridgeError
from bluefish_agent.task_context import context
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.dialogue import DialogueExecutor
from bluefish_agent.task_boundary import TaskBoundary
from bluefish_agent.task_delivery import ComputerExecutor
from bluefish_agent.goals import Goals,quiet_hour

ROOT=Path(os.environ.get('BLUEFISH_ROOT',str(Path(__file__).resolve().parents[3])))
class Settings(PluginConfigBase):
    config_version:str='1.0.0'
    enabled:bool=True
    timeout_seconds:int=Field(default=600,ge=30,le=3600)
    auto_send_files:bool=True
    catchup_seconds:int=Field(default=1800,ge=0,le=3600)
    desktop_runtime:bool=True
    owner_chat_channel:bool=True
    goal_quiet_start_hour:int=Field(default=23,ge=0,le=23)
    goal_quiet_end_hour:int=Field(default=8,ge=0,le=23)
class Config(PluginConfigBase):plugin:Settings=Field(default_factory=Settings)

class Assistant(MaiBotPlugin):
    config_model=Config
    async def on_load(self):
        self.store=JobStore(self.ctx.paths.data_dir)
        self.owner_id=str(tomllib.loads((ROOT/'BlueFish/plugins/bluefish_skills/config.toml').read_text('utf-8'))['plugin']['owner_qq'])
        self.bot_id=str(tomllib.loads((ROOT/'BlueFish/config/bot_config.toml').read_text('utf-8'))['bot']['qq_account'])
        self.settings=json.loads((ROOT/'app/integrations/assistant.json').read_text('utf-8'))
        self.workspaces=Path(self.settings['workspaces']);self.workspaces.mkdir(parents=True,exist_ok=True)
        self.last_ping=0.;self.store.recover()
        self.conversations=Conversations(self.store,self.workspaces)
        channel_settings=json.loads((ROOT/'app/integrations/dsh-channel.json').read_text('utf-8')) if (ROOT/'app/integrations/dsh-channel.json').exists() else {'url':'http://127.0.0.1:8772/v1/channel','token_file':str(self.store.directory/'desktop-channel-token')}
        self.channel=DesktopChannel(channel_settings)
        self.memory_store=None
        path=ROOT/'BlueFish/plugins/bluefish_memory/store.py';spec=importlib.util.spec_from_file_location('bluefish_channel_memory',path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        self.memory_store=module.Store(ROOT/'BlueFish/data/plugins/local.bluefish-memory/memory.sqlite3')
        scope=await self.owner_scope()
        if scope:
            with self.store.db() as db:existing=db.execute('SELECT 1 FROM shared_conversations WHERE scope=? AND active=1',(scope,)).fetchone()
            if not existing:
                previous=next((j for j in self.store.list(scope) if j['session_id'] and list((Path.home()/'.dsh/sessions').glob('*/'+j['session_id']))),None)
                self.conversations.new(scope,adopt=previous,if_missing=True)
        self.desktop_sync_task=asyncio.create_task(self.sync_desktop())
        self.worker=None;self.worker_task=None;self.notify_task=asyncio.create_task(self.notifications())
        self.catchup_task=asyncio.create_task(self.catch_up())
        if self.config.plugin.enabled:self.start_worker()
        self.ctx.logger.info('电脑任务助手已加载：管理员私聊 → 持久队列 → DSH → 回执')
    def release_service(self):
        from bluefish_agent.release_service import Releases
        if not hasattr(self,'_release_service'):self._release_service=Releases(self.task_boundary.repositories)
        return self._release_service
    async def watch_releases(self):
        while True:
            try:
                scope=await self.owner_scope()
                allowed=bool(scope and self.config.plugin.enabled and await self.allowed(scope))
                await asyncio.to_thread(self.release_service().tick,lambda value:allowed and value==scope)
                from datetime import datetime,timezone,timedelta
                quiet=quiet_hour(datetime.now(timezone(timedelta(hours=8))).hour,self.config.plugin.goal_quiet_start_hour,self.config.plugin.goal_quiet_end_hour)
                if allowed and not quiet:
                    notice=await asyncio.to_thread(self.release_service().claim_notice,scope)
                    if notice:
                        confirmed=False
                        try:
                            response=await self.ctx.send.text('交付已按确认的策略合并：'+notice['url'],scope,return_details=True);confirmed=isinstance(response,dict) and bool(response.get('sent'))
                        finally:await asyncio.to_thread(self.release_service().notice_receipt,notice['release'],confirmed)

            except asyncio.CancelledError:raise
            except Exception:self.ctx.logger.warning('交付状态检查未完成，不重复未知写入')
            await asyncio.sleep(30)
    async def release_action(self,arguments,scope):
        from bluefish_agent.release_capability import CAPABILITY,execute
        from jsonschema import validate
        validate(arguments,CAPABILITY['parameters'])
        scope=scope or await self.owner_scope()
        if not self.config.plugin.enabled or not scope or not await self.allowed(scope):raise ValueError('仅管理员可操作交付')
        projects=self.core.projects
        project=projects.get(scope,arguments['project_id']) if arguments.get('project_id') else projects.for_conversation(scope,self.conversations.active(scope)['id'])
        return await asyncio.to_thread(execute,self.release_service(),scope,project['id'],arguments)
    @API('bluefish.provider.release',description='独立仓库交付服务',public=True)
    async def release_api(self,operation: str='',arguments: dict=None,stream_id: str='') -> dict:
        if operation!='bluefish_repository_release' or not isinstance(arguments,dict):return {'success':False,'error':'不支持的交付操作'}
        try:return await self.release_action(arguments,stream_id)
        except Exception as error:return {'success':False,'error':str(error)[:250] if isinstance(error,ValueError) else type(error).__name__}
    @Command('bluefish_release_commands',description='核对快照后提交发布合并',pattern=r'^/(?P<release_command>交付快照|提交交付|推送交付|发布交付|自动合并交付|合并交付|写回交付|同步交付|交付状态|停止自动合并)(?:\s+(?P<release_argument>[\s\S]*))?$')
    async def release_command(self,stream_id='',platform='',user_id='',matched_groups=None,**kwargs):
        if platform!='qq' or str(user_id)!=self.owner_id or not await self.allowed(stream_id):return False,'管理员专用',2
        name=(matched_groups or {}).get('release_command','');argument=str((matched_groups or {}).get('release_argument') or '').strip()
        action={'交付快照':'snapshot','提交交付':'commit','推送交付':'push','发布交付':'publish','自动合并交付':'publish','合并交付':'merge','写回交付':'apply','同步交付':'sync','交付状态':'status','停止自动合并':'stop_auto'}[name]
        args={'action':action}
        if action=='snapshot':args['title']=argument or 'BlueFish project update'
        elif argument:args['release_id']=argument
        if name=='自动合并交付':args['auto_merge']=True
        try:
            result=await self.release_action(args,stream_id);value=result.get('release') or next(iter(result.get('releases',[])),None)
            if not value:text='当前项目还没有交付快照。'
            else:
                effects=value['effects'];pr=effects.get('pr',{}).get('result',{});merged=effects.get('merge',{}).get('result',{}).get('merged')
                text=('已合并：'+pr.get('url','') if merged else 'PR：'+pr['url'] if pr.get('url') else '交付快照：'+value['id']+'；'+str(len(value['payload']['files']))+'份文件改动')
                if name=='交付快照':text+='；请在面板核对差异后发布。'
                elif (result.get('result') or {}).get('waiting_for_checks'):text+='；等待CI通过，尚未合并。'
                elif value.get('auto_state')=='waiting':text+='；将在CI通过后尝试合并，最多等待一小时。'
            await self.ctx.send.text(text,stream_id);return True,'交付状态已返回',2
        except Exception as error:
            await self.ctx.send.text('交付未完成：'+(str(error)[:200] if isinstance(error,ValueError) else type(error).__name__),stream_id);return False,'交付未确认',2
    def model_settings(self):
        doc=tomllib.loads((ROOT/'BlueFish/config/model_config.toml').read_text('utf-8'))
        provider=next(p for p in doc['api_providers'] if p['name']=='DeepSeek')
        model=next((m['model_identifier'] for m in doc['models'] if m.get('api_provider')=='DeepSeek' and 'flash' in m.get('name','')),None)
        return provider,model
    def environment(self):
        provider,_=self.model_settings()
        env=os.environ.copy();env.update(ELECTRON_RUN_AS_NODE='1',DEEPSEEK_API_KEY=provider['api_key']);return env
    def start_worker(self):
        provider,model=self.model_settings()
        if self.config.plugin.desktop_runtime:
            if not self.channel:raise ValueError('请先安装DSH桌面通道；不会回退到另一套执行器')
            self.core=AssistantCore(self.store,self.conversations)
            self.task_boundary=TaskBoundary(self.core.projects)
            self.worker=SharedWorker(self.store,self.channel,self.conversations,self.config.plugin.timeout_seconds,[provider['api_key']],self.task_boundary.brief,self.task_boundary.conversation)
        else:self.worker=DshWorker(self.store,self.settings['command'],self.environment,self.workspaces,self.settings['overlay'],self.config.plugin.timeout_seconds,[provider['api_key']])
        if self.config.plugin.desktop_runtime:
            from bluefish_agent.task_delivery import TaskDelivery
            self.computer=ComputerExecutor(self.worker,TaskDelivery(self.store,self.workspaces,self.task_boundary.brief))
            if not getattr(self,'release_task',None) or self.release_task.done():self.release_task=asyncio.create_task(self.watch_releases())
            from bluefish_agent.agent_core.planning import host_runtime
            self.computer.delivery.planning=host_runtime(self.store,'qq',self.generate_dialogue)
            self.core.register('dsh_desktop',self.computer)
            from bluefish_agent.solver import install
            if model:
                self.computer=install(self.core,self.workspaces,provider,model,'qq',attached=self.task_boundary.repositories.active)
            self.core.register('dialogue',DialogueExecutor(self.store,self.core.projects,self.generate_dialogue,self.execute_software,self.computer,self.persona(),create_goal=lambda job:self.goals.create(job['scope'],job['task'],context(self.store,job['id'])['conversation_id'],request_key=job['id'])))
            for scope in {c['scope'] for c in self.conversations.list_all()}:
                self.core.projects.bootstrap(scope)
            self.goals=Goals(self.core)
            with self.store.db() as db:db.execute("UPDATE goal_notices SET state='uncertain' WHERE state='sending'")
            self.goal_task=asyncio.create_task(self.goals.run(self.generate_goal_plan,lambda:self.config.plugin.enabled,self.allowed))
            self.goal_notice_task=asyncio.create_task(self.goal_notifications())
            self.worker_task=asyncio.create_task(self.core.run())
        else:self.worker_task=asyncio.create_task(self.worker.run())
    async def on_unload(self):
        if self.worker:await self.worker.stop()
        tasks=[t for t in (self.worker_task,self.notify_task,self.catchup_task,self.desktop_sync_task,getattr(self,'goal_task',None),getattr(self,'goal_notice_task',None),getattr(self,'release_task',None)) if t]
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
    async def on_config_update(self,scope,config_data,version):
        if scope!='self':return
        self.set_plugin_config(config_data)
        if self.worker:await self.worker.stop()
        if self.worker_task:self.worker_task.cancel();await asyncio.gather(self.worker_task,return_exceptions=True)
        for task in (getattr(self,'goal_task',None),getattr(self,'goal_notice_task',None),getattr(self,'release_task',None)):
            if task:task.cancel();await asyncio.gather(task,return_exceptions=True)
        if self.config.plugin.enabled:self.start_worker()
    async def owner_scope(self):
        owner=await self.ctx.chat.get_stream_by_user_id(self.owner_id,'qq')
        return str(owner.get('stream_id') or owner.get('session_id') or '') if owner and not owner.get('is_group_session') and owner.get('platform')=='qq' and str(owner.get('user_id'))==self.owner_id else ''
    async def allowed(self,scope):return bool(scope and scope==await self.owner_scope())
    @staticmethod
    def normalize_command(raw):
        raw=raw.strip()
        if len(raw)>=2 and (raw[0],raw[-1]) in [('「','」'),('“','”'),('"','"')]:raw=raw[1:-1].strip()
        return '/'+raw[1:] if raw.startswith('／') else raw
    async def catch_up(self):
        # Only the latest recent owner message can be caught up; not an old backlog.
        await asyncio.sleep(2)
        try:
            if not self.config.plugin.enabled or self.config.plugin.catchup_seconds<=0:return
            scope=await self.owner_scope()
            if not scope:return
            messages=await recent_messages(self.ctx,scope,limit=30,hours=1)
            rows=[m for m in messages if str(((m.get('message_info') or {}).get('user_info') or {}).get('user_id') or m.get('user_id') or '')==self.owner_id and not m.get('is_notify')]
            if not rows:return
            def stamp(m):
                value=m.get('timestamp') or 0
                try:return float(value)
                except (ValueError,TypeError):
                    from datetime import datetime
                    return datetime.fromisoformat(str(value)).timestamp()
            latest=max(rows,key=stamp)
            if not -5<=time.time()-stamp(latest)<=self.config.plugin.catchup_seconds:return
            raw=self.normalize_command(str(latest.get('processed_plain_text') or ''));parts=raw.split(maxsplit=1)
            if len(parts)!=2 or parts[0] not in ('/任务','/电脑任务','/续任务','/附件任务'):return
            if not (latest.get('message_id') or latest.get('id')):return
            await self.command(stream_id=scope,platform='qq',user_id=self.owner_id,matched_groups={'computer_command':raw},message=latest)
        except Exception as exc:self.ctx.logger.warning('启动时未补处理最近任务：%s；不会根据不明确身份创建任务',type(exc).__name__)
    def remember(self,event):
        # Only a compact task outcome is added to daily memory, never raw DSH tool traces.
        path=ROOT/'BlueFish/plugins/bluefish_memory/store.py';spec=importlib.util.spec_from_file_location('assistant_memory_store',path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        store=module.Store(ROOT/'BlueFish/data/plugins/local.bluefish-memory/memory.sqlite3')
        job=self.store.get(event['job'],event['scope']);files='、'.join(a['name'] for a in job['artifacts'])[:250]
        store.append(event['scope'],'assistant:'+str(event['id']),time.time(),self.bot_id+':肥鱼@电脑任务','【电脑任务回执摘要】任务编号：'+event['job']+'\n'+event['body']['text'][:1150]+('\n本地输出：'+files if files else '')+'\n这是任务运行回执，附件送达状态另查任务通知记录。')
    async def notifications(self):
        while True:
            try:
                from datetime import datetime,timezone,timedelta
                quiet=quiet_hour(datetime.now(timezone(timedelta(hours=8))).hour,self.config.plugin.goal_quiet_start_hour,self.config.plugin.goal_quiet_end_hour)
                event=self.store.claim_event(exclude_goal=quiet) if self.config.plugin.enabled else None
                if not event:await asyncio.sleep(.5);continue
                sent=False;receipt={'error':'unconfirmed'}
                try:
                    if not await self.allowed(event['scope']):raise ValueError('Owner scope changed')
                    if event['kind'].startswith('file-'):
                        if not self.config.plugin.auto_send_files:raise ValueError('File delivery disabled')
                        job=self.store.get(event['job'],event['scope']);workspace=self.workspaces/job['id'];file=confined(workspace,workspace/event['body']['relative_path'])
                        if file.stat().st_size!=event['body']['bytes'] or file.stat().st_size>10*1024*1024:raise ValueError('Artifact size changed')
                        raw=file.read_bytes()
                        if hashlib.sha256(raw).hexdigest()!=event['body']['sha256']:raise ValueError('Artifact changed after verification')
                        snapshot=self.store.directory/'deliveries'/job['id']/file.name;snapshot.parent.mkdir(parents=True,exist_ok=True);snapshot.write_bytes(raw)
                        response=await self.ctx.api.call('adapter.napcat.action.call',action_name='upload_private_file',params={'user_id':self.owner_id,'file':str(snapshot),'name':file.name})
                        sent=isinstance(response,dict) and response.get('status')=='ok' and response.get('retcode',0)==0;receipt={'api_confirmed':sent,'retcode':response.get('retcode') if isinstance(response,dict) else None,'file_id':(response.get('data') or {}).get('file_id') if isinstance(response,dict) and isinstance(response.get('data'),dict) else None}
                    else:
                        from bluefish_agent.task_intake import compact
                        job=self.store.get(event['job'],event['scope'])
                        is_computer=event['body'].get('channel')!='chat' or bool(job['artifacts'])
                        text=('收到，我来处理。' if event['kind']=='queued' else compact(job)) if is_computer else event['body']['text']
                        response=await self.ctx.send.text(text,event['scope'],return_details=True)
                        sent=isinstance(response,dict) and bool(response.get('sent'));receipt={'sent':sent,'message_id':response.get('message_id') if isinstance(response,dict) else None}
                    self.store.event_receipt(event['id'],sent,receipt)
                    if sent and event['body'].get('channel')!='chat' and event['kind'] in ('completed','partial','failed','cancelled','interrupted','handed_off'):
                        try:await asyncio.to_thread(self.remember,event)
                        except Exception:self.ctx.logger.warning('任务回执记忆写回未完成，任务原始记录仍保留')
                except Exception as exc:self.store.event_receipt(event['id'],False,{'error_type':type(exc).__name__})
            except asyncio.CancelledError:raise
            except Exception:
                self.ctx.logger.warning('任务通知本轮未完成，不自动重复发送结果未知的通知')
                await asyncio.sleep(2)
    async def goal_notifications(self):
        from datetime import datetime,timezone,timedelta
        while True:
            try:
                hour=datetime.now(timezone(timedelta(hours=8))).hour
                quiet=quiet_hour(hour,self.config.plugin.goal_quiet_start_hour,self.config.plugin.goal_quiet_end_hour)
                notice=self.goals.claim_notice() if self.config.plugin.enabled and not quiet else None
                if notice:
                    sent=False
                    try:
                        if await self.allowed(notice['scope']):
                            goal=self.goals.get(notice['scope'],notice['goal'])
                            r=await self.ctx.send.text('【肥鱼目标 '+notice['goal'][:8]+'】'+goal['objective'][:100]+'\n'+notice['text'],notice['scope'],return_details=True)
                            sent=isinstance(r,dict) and bool(r.get('sent'))
                    finally:self.goals.notice_receipt(notice['id'],sent)
            except asyncio.CancelledError:raise
            except Exception:self.ctx.logger.warning('目标通知未确认，不自动重复发送')
            await asyncio.sleep(3)

    def persona(self):
        config=tomllib.loads((ROOT/'BlueFish/config/bot_config.toml').read_text('utf-8'))
        return '\n'.join(str(config.get('personality',{}).get(k) or '') for k in ('personality_core','personality','identity','reply_style'))[:3000]

    async def generate_goal_plan(self,messages):
        return await self.generate_dialogue(messages,max_tokens=3600)

    async def generate_dialogue(self,messages,max_tokens=1800):
        result=await self.ctx.llm.generate(prompt=messages,task_name='memory',max_tokens=max_tokens,temperature=.4)
        if not result.get('success') or not str(result.get('response') or '').strip():raise ConnectionError('assistant_generation_failed')
        return str(result['response']).strip()

    async def execute_software(self,job):
        from bluefish_agent.execution import RequestExecutor
        from jsonschema import validate,ValidationError
        catalogue=[t for t in json.loads((ROOT/'app/integrations/capabilities.json').read_text('utf-8')) if t.get('software') in ('qq','memory','douyin')]
        from bluefish_agent.release_capability import CAPABILITY as RELEASE_CAPABILITY,intent as release_intent
        import copy
        delivery=copy.deepcopy(RELEASE_CAPABILITY);requested=release_intent(job['task']);delivery['parameters']['properties']['action']['enum']=['status','checks']+([requested] if requested else [])
        catalogue.append(delivery)
        catalogue.append({'name':'bluefish_goal_query','description':'只读查看长期目标进度、阻塞和待确认事项；goal_id为空列出目标。','parameters':{'type':'object','properties':{'goal_id':{'type':'string'}},'additionalProperties':False}})
        catalogue.append({'name':'bluefish_project_recall','description':'查询当前项目的历史对话与任务结果，优先用于项目约定、过去任务、刚才聊天中的事实。query填写关键实体或关键词。','parameters':{'type':'object','properties':{'query':{'type':'string','minLength':1,'maxLength':300}},'required':['query'],'additionalProperties':False}})
        async def authorized(scope,operation='',arguments=None):
            if operation=='bluefish_repository_release':
                action=(arguments or {}).get('action')
                if action not in ('status','checks') and action!=release_intent(job['task']):return False
                if (arguments or {}).get('auto_merge') and '自动合并' not in job['task']:return False
                if (arguments or {}).get('allow_no_checks') and not any(t in job['task'] for t in ('无CI','没有CI')):return False
            current=self.store.get(job['id'],job['scope'])
            return self.config.plugin.enabled and await self.allowed(scope) and not current['cancel']
        async def dispatch(operation,arguments,scope):
            if operation=='bluefish_repository_release':
                arguments=dict(arguments);project=context(self.store,job['id'])['project_id']
                if arguments.get('project_id',project)!=project:raise ValueError('交付必须属于当前请求的项目')
                arguments['project_id']=project
                return await self.release_action(arguments,scope)
            if operation=='bluefish_goal_query':
                if arguments.get('goal_id'):return {'success':True,'goal':self.goals.get(scope,arguments['goal_id'])}
                return {'success':True,'goals':[{k:g[k] for k in ('id','objective','state','error','used_tasks','max_tasks')} for g in self.goals.list(scope)]}
            if operation=='bluefish_project_recall':
                p=self.core.projects.for_conversation(scope,context(self.store,job['id'])['conversation_id'])
                return self.core.projects.search(scope,p['id'],arguments['query'])
            spec=next(t for t in catalogue if t['name']==operation)
            return await self.ctx.api.call(spec['endpoint'],operation=operation,arguments=arguments,stream_id=scope)
        def arguments(value,schema):
            try:validate(value,schema)
            except ValidationError:raise ValueError('invalid_arguments') from None
        runner=RequestExecutor(self.store.directory/'software-requests',catalogue,self.generate_dialogue,dispatch,authorized,arguments,read_only=('bluefish_project_recall','bluefish_goal_query'))
        return await runner.run(job['scope'],job['id'],job['task'])

    @HookHandler('chat.receive.after_process',name='bluefish_desktop_channel_route',mode=HookMode.BLOCKING,order=HookOrder.EARLY,timeout_ms=5000)
    async def route_owner_message(self,**kwargs):
        message=kwargs.get('message') or {};info=message.get('message_info') or {};user=info.get('user_info') or {}
        if not self.config.plugin.enabled or not self.config.plugin.desktop_runtime or not self.config.plugin.owner_chat_channel:return {'action':'continue'}
        if message.get('is_notify') or info.get('group_info') or str(user.get('user_id') or message.get('user_id') or '')!=self.owner_id or message.get('platform')!='qq':return {'action':'continue'}
        text=str(message.get('processed_plain_text') or '').strip()
        if not text or self.normalize_command(text).startswith('/'):return {'action':'continue'}
        scope=await self.owner_scope()
        if not scope:return {'action':'continue'}
        if self.memory_store:await asyncio.to_thread(self.memory_store.capture_qq,scope,message)
        # A narrow internal command preserves normal Host storage/media registration,
        # without matching or changing any other user's messages.
        updated=dict(message);updated['processed_plain_text']='/__bluefish_channel__ '+text
        return {'action':'continue','modified_kwargs':{'message':updated}}

    @Command('bluefish_desktop_channel',description='管理员私聊的DSH通道',pattern=r'^/__bluefish_channel__ (?P<channel_text>[\s\S]+)$')
    async def channel_message(self,stream_id='',platform='',user_id='',matched_groups=None,**kwargs):
        if platform!='qq' or str(user_id)!=self.owner_id or not await self.allowed(stream_id):return False,'管理员专用通道',2
        message=kwargs.get('message') or {};key=str(message.get('message_id') or message.get('id') or '')
        if not key:return False,'缺少原始消息编号',2
        try:
            text=str((matched_groups or {}).get('channel_text') or '')
            result=await self.operate('chat',task=text,stream_id=stream_id,api=True,request_key=key)
            from bluefish_agent.task_lifecycle import directive
            if directive(text)['mode']=='retry':
                from bluefish_agent.task_intake import compact
                await self.ctx.send.text(compact(result['job']),stream_id)
            return True,'已提交助理核心',2
        except Exception as exc:
            await self.ctx.send.text('助理请求未确认：'+(str(exc) if isinstance(exc,(ValueError,BridgeError)) else type(exc).__name__),stream_id)
            return False,'未接通，不切换到另一模型',2

    async def sync_desktop(self):
        while True:
            try:
                if self.channel and self.config.plugin.enabled and self.config.plugin.desktop_runtime:
                    scope=await self.owner_scope()
                    if scope:
                        for conv in self.conversations.list(scope):
                            if not conv['session_id']:continue
                            value=await self.channel.call(action='events',sessionId=conv['session_id'],cursor=conv['cursor'])
                            for event in value['events']:
                                if event.get('origin')!='desktop':continue
                                if event['kind']=='user' and event.get('text') and self.memory_store:
                                    execution=hasattr(self,'task_boundary') and self.task_boundary.is_execution(conv['id'])
                                    if event.get('at') and not execution:self.conversations.select(conv['id'],scope,activity_time=event['at'])
                                    if hasattr(self,'core'):self.core.projects.append(scope,conv['id'],'desktop:'+conv['session_id']+':'+str(event['seq']),'user',event['text'])
                                    if not execution:await asyncio.to_thread(self.memory_store.append,scope,'dsh-user:'+conv['session_id']+':'+str(event['seq']),time.time(),self.owner_id+':你@DSH桌面','【DSH桌面输入】'+event['text'])
                                if event['kind']=='assistant' and event.get('reason')=='completed' and event.get('text'):
                                    if hasattr(self,'core'):self.core.projects.append(scope,conv['id'],'desktop:'+conv['session_id']+':'+str(event['seq']),'assistant',event['text'])
                                    self.import_desktop_reply(conv,event)
                            self.conversations.update(conv['id'],scope,cursor=value['cursor'],mode=value['mode'])
            except asyncio.CancelledError:raise
            except Exception:self.ctx.logger.warning('DSH桌面对话同步本轮未完成，游标未确认前保留重读；不会重发未知QQ结果')
            await asyncio.sleep(2)

    def import_desktop_reply(self,conv,event):
        import uuid
        scope=conv['scope'];key='dsh-reply:'+conv['session_id']+':'+str(event['seq']);now=time.time()
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM jobs WHERE scope=? AND request_key=?',(scope,key)).fetchone():return
            identity=uuid.uuid4().hex[:16];original='【DSH桌面输入】'+str(event.get('user_text') or '桌面会话后续回复')
            db.execute('INSERT INTO jobs(id,scope,request_key,task,title,state,created,updated,session_id,summary) VALUES(?,?,?,?,?,?,?,?,?,?)',(identity,scope,key,original,'DSH桌面对话同步','completed',now,now,conv['session_id'],event['text']))
            spec={'kind':'chat','conversation_id':conv['id'],'source':'desktop','parent_id':'','input_ids':[],'acceptance':[]}
            db.execute('INSERT INTO task_context VALUES(?,?)',(identity,json.dumps(spec)))
            for kind,text in [('user',original),('assistant',event['text'])]:db.execute('INSERT INTO task_timeline(job,kind,text,created) VALUES(?,?,?,?)',(identity,kind,text,now))
            self.store._event(db,identity,'completed',{'channel':'chat','source':'desktop','text':event['text']})

    async def operate(self,action='list',task='',title='',task_id='',stream_id='',api=False,request_key='',parent_id='',input_ids=None,acceptance=None,conversation_id='',project_id='',brief='',goal_id='',plan_hash='',position=-1,max_tasks=6,window_seconds=3600,due=0):
        if not self.config.plugin.enabled or not await self.allowed(stream_id):return {'success':False,'error':'电脑任务仅限管理员真实QQ私聊，且功能须已启用'}
        if action=='health':
            desktop=False
            if self.config.plugin.desktop_runtime and self.channel:
                try:desktop=bool((await self.channel.call(action='health')).get('ok'))
                except BridgeError:pass
            return {'success':True,'coordinator':'BlueFish independent core' if self.config.plugin.desktop_runtime else 'legacy','engine':'DSH Desktop executor' if self.config.plugin.desktop_runtime else 'DSH headless','desktop_connected':desktop,'worker_running':bool(self.worker_task and not self.worker_task.done()),'permission_mode':'Desktop当前会话策略' if self.config.plugin.desktop_runtime else 'workspace-write','notification_states':self.store.event_counts()}
        if action in ('pipeline_create','pipeline_repair'):
            from bluefish_agent.stage_workflows import StageWorkflows
            stages=StageWorkflows(self.goals)
            goal=stages.create(stream_id,task,conversation_id,title or 'research,design,implementation',request_key,max_tasks,window_seconds,due) if action=='pipeline_create' else stages.repair(stream_id,goal_id,position,task,plan_hash)
            return {'success':True,'goal':goal}
        if action.startswith('repo_'):
            projects=self.core.projects
            project=projects.get(stream_id,project_id) if project_id else projects.for_conversation(stream_id,self.conversations.active(stream_id)['id'])
            repositories=self.task_boundary.repositories
            operation={'repo_prepare':repositories.prepare,'repo_status':repositories.status,'repo_diff':repositories.diff,'repo_deliver':repositories.deliver}.get(action)
            if operation is None:raise ValueError('未知仓库操作')
            arguments=(stream_id,project['id'],task) if action=='repo_prepare' else (stream_id,project['id'])
            value=await asyncio.to_thread(operation,*arguments)
            return {'success':True,'repository':value,'project_id':project['id']}
        if action.startswith('goal_'):
            if not hasattr(self,'goals'):return {'success':False,'error':'目标协调器未启用'}
            operation=action[5:]
            if operation=='list':return {'success':True,'goals':self.goals.list(stream_id)}
            if operation=='create':return {'success':True,'goal':self.goals.create(stream_id,task,conversation_id,max_tasks,window_seconds,due,request_key)}
            if operation=='status':return {'success':True,'goal':self.goals.get(stream_id,goal_id)}
            return {'success':True,'goal':self.goals.control(stream_id,goal_id,operation,plan_hash,position,task)}
        if action in ('projects','create_project','select_project','update_project','context'):
            if not hasattr(self,'core'):return {'success':False,'error':'独立核心未启用'}
            projects=self.core.projects
            if action=='projects':return {'success':True,'projects':projects.list(stream_id)}
            if action=='create_project':
                p=projects.create(stream_id,title,brief);c=projects.select(stream_id,p['id'])
                return {'success':True,'project':p,'conversation':c}
            if action=='select_project':return {'success':True,'project':projects.get(stream_id,project_id),'conversation':projects.select(stream_id,project_id)}
            if action=='update_project':return {'success':True,'project':projects.update(stream_id,project_id,brief)}
            c=self.conversations.get(conversation_id,stream_id) if conversation_id else self.conversations.active(stream_id)
            return {'success':True,'project':projects.for_conversation(stream_id,c['id']),'messages':projects.recent(stream_id,c['id'])}
        if action in ('conversations','conversation_status','desktop_takeover','qq_takeover','new_conversation','select_conversation'):
            if not self.channel:return {'success':False,'error':'未安装DSH桌面通道'}
            if action=='conversations':return {'success':True,'conversations':self.conversations.list(stream_id)}
            if action=='select_conversation' and self.task_boundary.is_execution(conversation_id):raise ValueError('执行会话不能作为日常聊天会话，请切换项目')
            if action=='select_conversation':return {'success':True,'conversation':self.conversations.select(conversation_id,stream_id)}
            if action=='new_conversation':
                p=self.core.projects.for_conversation(stream_id,self.conversations.active(stream_id)['id'])
                c=self.conversations.new(stream_id,title or '肥鱼个人助理');self.core.projects.bind(stream_id,p['id'],c['id'])
                return {'success':True,'conversation':c}
            conv=self.conversations.get(conversation_id,stream_id) if conversation_id else self.conversations.active(stream_id)
            execution=self.task_boundary.for_conversation(conv)
            bound=await self.worker.bind(execution)
            if action=='conversation_status':return {'success':True,'conversation':self.conversations.get(execution['id'],stream_id),'desktop':await self.channel.call(action='status',sessionId=bound['sessionId'])}
            mode='desktop' if action=='desktop_takeover' else 'qq'
            value=await self.channel.call(action='handoff',sessionId=bound['sessionId'],mode=mode)
            self.conversations.update(execution['id'],stream_id,mode=mode)
            return {'success':True,'conversation':self.conversations.get(execution['id'],stream_id),'desktop':value}
        if action=='ping':
            if time.monotonic()-self.last_ping<30:return {'success':False,'error':'诊断消息刚刚发送过，请稍后再试'}
            self.last_ping=time.monotonic();r=await self.ctx.send.text('肥鱼电脑任务助手已连接。\n发「/任务 帮我生成一份Markdown周计划」即可交办；「/任务列表」查进度，「/取消任务 任务编号」停止。',stream_id,return_details=True)
            return {'success':isinstance(r,dict) and bool(r.get('sent')),'receipt':r}
        if action in ('create','followup','create_with_file','chat'):
            if api:
                if not request_key:raise ValueError('外部创建任务须提供稳定request_key，避免重复提交')
            else:
                current=await current_request(self.ctx,stream_id,self.bot_id)
                task=self.normalize_command(current['text']);task=task.split(maxsplit=1)[1] if task.startswith(('/任务 ','/电脑任务 ')) else task
                request_key=current['message_id'] or str(current['stamp'])+':'+hashlib.sha256(current['text'].encode()).hexdigest()
            if action=='followup' and not parent_id:
                with self.store.db() as db:existing=db.execute('SELECT id FROM jobs WHERE scope=? AND request_key=?',(stream_id,request_key)).fetchone()
                if existing:
                    from bluefish_agent.task_context import context
                    parent_id=context(self.store,existing['id']).get('parent_id','')
                else:
                    from bluefish_agent.task_intake import resolve
                    conv=self.conversations.active(stream_id)
                    project=self.core.projects.for_conversation(stream_id,conv['id'])
                    reference=await resolve(self.store,stream_id,project['id'],task,self.generate_dialogue,force=True)
                    if reference['question']:raise ValueError(reference['question'])
                    parent_id=reference['parent_id']
            if action=='create_with_file':
                from bluefish_agent.qq_task_inputs import collect_recent, file_count
                with self.store.db() as db:existing=db.execute('SELECT id FROM jobs WHERE scope=? AND request_key=?',(stream_id,request_key)).fetchone()
                if existing:
                    from bluefish_agent.task_context import context
                    input_ids=context(self.store,existing['id']).get('input_ids',[])
                else:
                    items=await collect_recent(self.ctx,self.store,stream_id,self.owner_id,ROOT,request_key=request_key,count=file_count(task))
                    input_ids=[item['id'] for item in items]
            if self.config.plugin.desktop_runtime:
                job=self.core.submit(stream_id,request_key,task,title,parent_id=parent_id,input_ids=input_ids,acceptance=acceptance,conversation_id=conversation_id,kind='chat' if action=='chat' else 'task')
            else:
                job=self.store.create(stream_id,request_key,task,title,parent_id=parent_id,input_ids=input_ids,acceptance=acceptance,kind='chat' if action=='chat' else 'task')
            return {'success':True,'job':job,'note':'已进入电脑任务队列，不代表已完成；后台会把进度和结果发到当前管理员私聊'}
        if action=='list':return {'success':True,'jobs':[{k:j[k] for k in ('id','title','state','progress','created','updated')} for j in self.store.list(stream_id)]}
        if action=='status':return {'success':True,'job':self.store.get(task_id,stream_id)}
        if action=='cancel':return {'success':True,'job':self.store.cancel(task_id,stream_id),'note':'停止当前任务执行轮次；可能保留局部文件'}
        return {'success':False,'error':'不支持的任务操作'}
    @Tool('bluefish_assistant_task',description='管理员私聊交办电脑任务时使用：生成文档、处理任务目录中的文件、写代码、运行检查等，由DSH在独立工作目录后台执行。create直接采用Host当前原始消息，模型不能替换；任务完成后私聊回传结果和文件。followup继续修改上一任务（parent_id为空则最近任务），create_with_file处理管理员五分钟内刚发来的文件；list/status查任务进度及历史结果，cancel停止。不是普通聊天或QQ资料修改工具，不对群聊或其他用户开放。',platforms='qq',timeout_ms=15000,parameters={'type':'object','properties':{'action':{'type':'string','enum':['create','followup','create_with_file','list','status','cancel','health']},'title':{'type':'string'},'task_id':{'type':'string'},'parent_id':{'type':'string'}},'required':['action'],'additionalProperties':False})
    async def task_tool(self,action='list',title='',task_id='',parent_id='',stream_id='',**kwargs):
        try:return await self.operate(action,title=title,task_id=task_id,parent_id=parent_id,stream_id=stream_id)
        except Exception as exc:return {'success':False,'error':str(exc) if isinstance(exc,(ValueError,BridgeError)) else type(exc).__name__}
    @API('bluefish.provider.assistant',description='管理员电脑任务能力',public=True)
    async def software_dispatch(self,operation: str='',arguments: dict=None,stream_id: str='') -> dict:
        if operation!='bluefish_assistant_task' or not isinstance(arguments,dict):return {'success':False,'error':'不支持的能力'}
        from jsonschema import validate
        spec=next(i for i in json.loads((ROOT/'app/integrations/capabilities.json').read_text('utf-8')) if i['name']==operation);validate(arguments,spec['parameters'])
        return await self.operate(stream_id=stream_id,api=True,**arguments)
    @Command('bluefish_computer_tasks',description='项目、任务与执行端控制',pattern=r'^\s*(?P<computer_command>[「“"]?[/／](?:阶段流程|授权仓库|仓库状态|仓库差异|交付补丁|目标列表|目标状态|启动目标|暂停目标|停止目标|取消目标|目标|项目列表|新建项目|切换项目|项目背景|DSH接管|桌面接管|QQ接管|会话状态|新会话|附件任务|续任务|任务帮助|电脑任务|任务列表|任务状态|取消任务|任务)(?:\s+[\s\S]*)?[」”"]?)\s*$')
    async def command(self,stream_id='',platform='',user_id='',matched_groups=None,**kwargs):
        if platform!='qq' or str(user_id)!=self.owner_id or not await self.allowed(stream_id):return False,'仅管理员私聊支持电脑任务',2
        raw=self.normalize_command(str((matched_groups or {}).get('computer_command') or ''));parts=raw.split(maxsplit=1);name=parts[0];argument=parts[1] if len(parts)>1 else ''
        try:
            if name in ('/任务','/电脑任务','/附件任务','/续任务') and argument:
                message=kwargs.get('message') or {};key=str(message.get('message_id') or message.get('id') or '')
                if not key:
                    if not message.get('timestamp'):raise ValueError('缺少Host消息身份，未创建任务')
                    key=str(message['timestamp'])+':'+hashlib.sha256(raw.encode()).hexdigest()
                action={'/附件任务':'create_with_file','/续任务':'followup'}.get(name,'create');parent=''
                if name=='/续任务' and len(argument.split(maxsplit=1))==2 and len(argument.split()[0])==16:
                    parent,argument=argument.split(maxsplit=1)
                if not parent and name!='/附件任务' and self.config.plugin.desktop_runtime:
                    from bluefish_agent.task_intake import resolve
                    conv=self.conversations.active(stream_id)
                    project=self.core.projects.for_conversation(stream_id,conv['id'])
                    reference=await resolve(self.store,stream_id,project['id'],argument,self.generate_dialogue,force=name=='/续任务')
                    if reference['question']:
                        await self.ctx.send.text(reference['question'],stream_id);return True,'等待补充',2
                    parent=reference['parent_id']
                    if parent:action='followup'
                result=await self.operate(action,task=argument,parent_id=parent,stream_id=stream_id,api=True,request_key=key)
            elif name=='/阶段流程':
                message=kwargs.get('message') or {};key=str(message.get('message_id') or message.get('id') or '')
                if not key:raise ValueError('缺少原始消息编号')
                result=await self.operate('pipeline_create',stream_id=stream_id,task=argument,request_key='qq-pipeline-'+key)
            elif name in ('/授权仓库','/仓库状态','/仓库差异','/交付补丁'):
                action={'/授权仓库':'repo_prepare','/仓库状态':'repo_status','/仓库差异':'repo_diff','/交付补丁':'repo_deliver'}[name]
                result=await self.operate(action,stream_id=stream_id,task=argument)
            elif name in ('/目标','/目标列表','/目标状态','/启动目标','/暂停目标','/停止目标','/取消目标'):
                if name=='/目标':
                    message=kwargs.get('message') or {};key=str(message.get('message_id') or message.get('id') or '')
                    if not key:raise ValueError('缺少原始消息编号')
                    result=await self.operate('goal_create',stream_id=stream_id,task=argument,request_key='qq-goal-'+key)
                elif name=='/目标列表':result=await self.operate('goal_list',stream_id=stream_id)
                elif name=='/启动目标':
                    fields=argument.split()
                    if len(fields)!=2:raise ValueError('先用 /目标状态 编号 查看计划，再发送 /启动目标 编号 计划校验码')
                    g=self.goals.get(stream_id,fields[0])
                    if not g['plan_hash'] or fields[1]!=g['plan_hash'][:8]:raise ValueError('计划校验码不匹配，请重新查看计划')
                    result=await self.operate('goal_start' if g['state']=='ready' else 'goal_resume',stream_id=stream_id,goal_id=g['id'],plan_hash=g['plan_hash'])
                else:
                    action={'/目标状态':'goal_status','/暂停目标':'goal_pause','/停止目标':'goal_stop','/取消目标':'goal_cancel'}[name]
                    result=await self.operate(action,stream_id=stream_id,goal_id=argument)
            elif name in ('/项目列表','/新建项目','/切换项目','/项目背景'):
                if name=='/项目列表':result=await self.operate('projects',stream_id=stream_id)
                elif name=='/新建项目':result=await self.operate('create_project',stream_id=stream_id,title=argument)
                else:
                    p=self.core.projects
                    if name=='/切换项目':
                        rows=[r for r in p.list(stream_id) if argument in (r['id'],r['name'])]
                        if len(rows)!=1:raise ValueError('请提供项目名称或完整编号')
                        result=await self.operate('select_project',stream_id=stream_id,project_id=rows[0]['id'])
                    else:
                        current=p.for_conversation(stream_id,self.conversations.active(stream_id)['id'])
                        result=await self.operate('update_project',stream_id=stream_id,project_id=current['id'],brief=argument)
            elif name in ('/DSH接管','/桌面接管','/QQ接管','/会话状态','/新会话'):
                action={'/DSH接管':'desktop_takeover','/桌面接管':'desktop_takeover','/QQ接管':'qq_takeover','/会话状态':'conversation_status','/新会话':'new_conversation'}[name]
                result=await self.operate(action,stream_id=stream_id,title=argument)
            elif name=='/任务列表':result=await self.operate('list',stream_id=stream_id)
            elif name=='/任务状态':result=await self.operate('status',task_id=argument,stream_id=stream_id)
            elif name=='/取消任务':result=await self.operate('cancel',task_id=argument,stream_id=stream_id)
            else:
                await self.ctx.send.text('/任务 具体要求：后台处理\n/附件任务 要求：处理五分钟内最近一份文件\n/附件任务 最近2份 按地区汇总销售额，输出 summary.json（最多5份）\n/续任务 要求：继续修改最近任务（可先写编号）\n/任务列表\n/任务状态 编号\n/取消任务 编号\n文件在每个任务的 outputs 中，完成后会私聊回传。',stream_id);return True,'任务帮助',2
            if name in ('/任务','/电脑任务','/附件任务','/续任务') and result.get('success'):
                from bluefish_agent.task_lifecycle import directive
                if directive(argument)['mode']=='retry':
                    from bluefish_agent.task_intake import compact
                    await self.ctx.send.text(compact(result['job']),stream_id)
                return True,'任务已处理，回执由通知队列发送',2
            if name=='/阶段流程' and result.get('goal'):
                g=result['goal'];count=sum(s['revision']==g['revision'] for s in g['steps'])
                await self.ctx.send.text('已生成'+str(count)+'阶段计划，尚未执行；请在电脑面板核对并启动，或发送 /目标状态 '+g['id']+' 查看。',stream_id)
                return True,'阶段计划已保存',2
            if result.get('repository'):
                value=result['repository']
                text=('补丁已生成，含'+str(len(value['files']))+'份文件改动；请在电脑面板下载。' if value.get('sha256') else '已创建独立分支工作副本：'+value['branch'] if name=='/授权仓库' else '当前改动：'+str(value.get('status') or value.get('tracked_diff') or value.get('untracked') or '暂无改动')[:300])
                await self.ctx.send.text(text,stream_id);return True,'仓库操作已处理',2
            if 'goals' in result:text='\n'.join(g['id']+' · '+g['state']+' · '+g['objective'][:80] for g in result['goals']) or '尚无长期目标'
            elif result.get('goal'):
                g=result['goal'];text='目标：'+g['id']+'\n状态：'+g['state']+'\n'+g['objective']+'\n任务预算：'+str(g['used_tasks'])+'/'+str(g['max_tasks'])+'；授权窗口：'+str(g['window_seconds']//60)+'分钟'
                for step in g['steps']:
                    if step['revision']==g['revision']:text+='\n'+str(step['position']+1)+'. '+step['data']['title']+'：'+step['data']['task']+'；验收：'+','.join(a['file'] for a in step['data']['acceptance'])
                if g['error']:text+='\n'+g['error']
                if g['plan_hash'] and g['state'] in ('ready','paused'):text+='\n启动命令：/启动目标 '+g['id']+' '+g['plan_hash'][:8]
            elif 'projects' in result:text='\n'.join(p['name']+' · '+p['id'] for p in result['projects']) or '尚无项目，可发送 /新建项目 名称'
            elif result.get('project') and not result.get('conversation'):text='项目背景已保存：'+result['project']['name']
            elif result.get('conversation'):
                c=result['conversation'];text='当前会话：'+c['id']+'\nDSH：'+(c['session_id'] or '首次交办时创建')+'\n控制端：'+('QQ' if c['mode']=='qq' else 'DSH桌面')
            elif 'jobs' in result:text='\n'.join(j['id']+' · '+j['state']+' · '+j['title'] for j in result['jobs']) or '还没有电脑任务。'
            elif result.get('job'):
                from bluefish_agent.task_intake import compact
                text=compact(result['job'])
            else:text=result.get('error','操作未确认')
            await self.ctx.send.text(text,stream_id);return True,'任务操作已处理',2
        except Exception as exc:
            await self.ctx.send.text('任务操作未完成：'+(str(exc) if isinstance(exc,(ValueError,BridgeError)) else type(exc).__name__),stream_id);return False,'未完成',2

def create_plugin():return Assistant()
