"""One scoped conversation, one Desktop runtime; QQ is an authenticated channel."""
from pathlib import Path
import asyncio,json,uuid,urllib.request,urllib.error,time,hashlib,shutil
from .assistant import TERMINAL,confined,artifacts_in,prepare_workspace
from .task_context import context,input_items,verification_text

class BridgeError(RuntimeError):pass
class DesktopChannel:
    def __init__(self,settings):self.settings=settings
    async def call(self,**body):
        def request():
            url=self.settings['url']
            if url!='http://127.0.0.1:8772/v1/channel':raise BridgeError('桌面通道地址不受支持')
            try:token=Path(self.settings['token_file']).read_text('utf-8').strip()
            except OSError:raise BridgeError('DSH桌面通道未安装或凭据文件不可用；不会回退到另一模型') from None
            req=urllib.request.Request(url,data=json.dumps(body).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
            try:
                with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=25) as response:return json.load(response)
            except urllib.error.HTTPError as exc:
                try:error=json.load(exc).get('error','桌面通道未确认操作')
                except ValueError:error='桌面通道未确认操作'
                raise BridgeError(error) from None
            except (urllib.error.URLError,TimeoutError,OSError):raise BridgeError('DSH桌面连接不可用；没有启动第二个模型或自动重发') from None
        return await asyncio.to_thread(request)

class Conversations:
    def __init__(self,store,workspaces):self.store=store;self.workspaces=Path(workspaces)
    def get(self,identity,scope):
        with self.store.db() as db:row=db.execute('SELECT * FROM shared_conversations WHERE id=? AND scope=?',(identity,scope)).fetchone()
        if not row:raise ValueError('会话不存在或不属于当前管理员')
        return dict(row)
    def active(self,scope):
        with self.store.db() as db:row=db.execute('SELECT * FROM shared_conversations WHERE scope=? AND active=1',(scope,)).fetchone()
        return dict(row) if row else self.new(scope,if_missing=True)
    def new(self,scope,title='肥鱼个人助理',adopt=None,if_missing=False,activate=True):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if if_missing:
                existing=db.execute('SELECT * FROM shared_conversations WHERE scope=? AND active=1',(scope,)).fetchone()
                if existing:return dict(existing)
            identity=uuid.uuid4().hex
            workspace=str((self.workspaces/'conversations'/identity).resolve());sid=''
            if adopt:
                workspace=str(confined(self.workspaces,self.workspaces/adopt['id']));sid=adopt['session_id']
            if activate:db.execute('UPDATE shared_conversations SET active=0 WHERE scope=?',(scope,))
            db.execute('INSERT INTO shared_conversations VALUES(?,?,?,?,?,?,?,?)',(identity,scope,title[:80],workspace,sid,int(activate),0,'qq'))
            if activate:db.execute('INSERT INTO shared_selection VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET changed=excluded.changed',(scope,time.time()))
        return self.get(identity,scope)
    def for_job(self,job):
        spec=context(self.store,job['id'])
        if spec.get('conversation_id'):return self.get(spec['conversation_id'],job['scope'])
        if spec.get('parent_id'):
            parent=context(self.store,spec['parent_id'])
            if parent.get('conversation_id'):return self.get(parent['conversation_id'],job['scope'])
        return self.active(job['scope'])
    def update(self,identity,scope,**fields):
        self.get(identity,scope)
        if set(fields)-{'session_id','cursor','mode'}:raise ValueError('不支持的会话字段')
        with self.store.db() as db:
            for field,value in fields.items():db.execute('UPDATE shared_conversations SET '+field+'=? WHERE id=? AND scope=?',(value,identity,scope))
    def select(self,identity,scope,activity_time=None):
        self.get(identity,scope)
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE')
            previous=db.execute('SELECT changed FROM shared_selection WHERE scope=?',(scope,)).fetchone()
            stamp=time.time() if activity_time is None else float(activity_time)
            if previous and stamp<float(previous['changed']):return self.active(scope)
            db.execute('UPDATE shared_conversations SET active=0 WHERE scope=?',(scope,));db.execute('UPDATE shared_conversations SET active=1 WHERE id=? AND scope=?',(identity,scope))
            db.execute('INSERT INTO shared_selection VALUES(?,?) ON CONFLICT(scope) DO UPDATE SET changed=excluded.changed',(scope,stamp))
        return self.get(identity,scope)
    def list(self,scope):
        with self.store.db() as db:return [dict(r) for r in db.execute('SELECT * FROM shared_conversations WHERE scope=? ORDER BY rowid DESC LIMIT 30',(scope,))]
    def list_all(self):
        with self.store.db() as db:return [dict(r) for r in db.execute('SELECT * FROM shared_conversations')]

class SharedWorker:
    def __init__(self,store,channel,conversations,timeout=600,secrets=(),context_provider=None,conversation_provider=None):
        self.store=store;self.channel=channel;self.conversations=conversations;self.workspaces=conversations.workspaces;self.timeout=timeout;self.secrets=tuple(s for s in secrets if s);self.context_provider=context_provider;self.stopping=False;self.current=None
        self.conversation_provider=conversation_provider or conversations.for_job
    def clean(self,text):
        import re
        text=str(text)
        for secret in self.secrets:text=text.replace(secret,'[密钥已隐藏]')
        return re.sub(r'(?i)\bsk-[A-Za-z0-9_-]{16,}','[密钥已隐藏]',text)
    async def bind(self,conversation):
        workspace=Path(conversation['workspace'])
        if conversation['session_id'] and not workspace.is_dir():raise BridgeError('会话原工作目录已丢失，未创建空目录替代；请恢复目录或新建会话')
        workspace.mkdir(parents=True,exist_ok=True)
        if not (workspace/'.bluefish-acl-ready').exists():
            await prepare_workspace(workspace,self.workspaces);(workspace/'.bluefish-acl-ready').touch()
        value=await self.channel.call(action='open',conversationId=conversation['id'],sessionId=conversation['session_id'] or None,workspace=str(workspace),title=conversation['title'])
        self.conversations.update(conversation['id'],conversation['scope'],session_id=value['sessionId'],mode=value['mode'],**({'cursor':value['cursor']} if conversation['cursor']==0 else {}))
        return value
    async def run_job(self,job,kind_override=None,execution=None):
        from .execution_protocol import ExecutionResult
        def finish(identity,state,summary='',error='',artifacts=()):
            if execution is None:return self.store.finish(identity,state,summary,error=error,artifacts=artifacts)
            execution.result=ExecutionResult(state,summary,error,list(artifacts))
        receipt={}
        if self.store.get(job['id'],job['scope'])['cancel']:
            finish(job['id'],'cancelled',error='启动前取消；未向DSH发送');return
        spec=context(self.store,job['id']);kind=kind_override or spec.get('kind','task')
        if kind!='chat' and execution is None:raise ValueError('电脑执行必须接收ExecutionRequest')
        conversation=await asyncio.to_thread(self.conversation_provider,job);snapshot=self.workspaces/job['id'];snapshot.mkdir(parents=True,exist_ok=True)
        (snapshot/'task.txt').write_text(job['task'],'utf-8')
        workspace=Path(conversation['workspace']);sid=''
        try:
            bound=await self.bind(conversation);sid=bound['sessionId'];self.current=(sid,job['id']);self.store.update(job['id'],'使用同一个DSH桌面会话',sid)
            if bound['mode']!='qq':
                try:await self.channel.call(action='handoff',sessionId=sid,mode='qq',inputTime=job['created'])
                except BridgeError:finish(job['id'],'handed_off',error='DSH桌面仍在执行或有更新的接管请求。本条输入保留但尚未执行；桌面结束后发送 /QQ接管，再交办。');return
            for item in input_items(self.store,job['scope'],spec.get('input_ids',[])):
                source=confined(self.store.directory/'inputs',self.store.directory/'inputs'/item['id']/item['name']);raw=await asyncio.to_thread(source.read_bytes)
                if hashlib.sha256(raw).hexdigest()!=item['sha256']:raise ValueError('输入文件已变化')
                target=workspace/'inputs'/item['id']/item['name'];target.parent.mkdir(parents=True,exist_ok=True)
                if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest()!=item['sha256']:raise ValueError('会话中的输入副本已被修改，请重新提供文件')
                target.write_bytes(raw)
            out=workspace/'outputs'/job['id'];out.mkdir(parents=True,exist_ok=True)
            parent_note=''
            if spec.get('parent_id'):
                parent=self.store.get(spec['parent_id'],job['scope']);reference=workspace/'requests'/(job['id']+'-parent.md');reference.parent.mkdir(exist_ok=True)
                if parent['session_id']!=sid:
                    for artifact in parent['artifacts']:
                        source=confined(self.workspaces/parent['id'],self.workspaces/parent['id']/artifact['relative_path'])
                        raw=source.read_bytes()
                        if hashlib.sha256(raw).hexdigest()!=artifact['sha256']:raise ValueError('父任务交付物已变化，未迁移')
                        target=workspace/'inputs'/('parent-'+parent['id'])/source.name;target.parent.mkdir(parents=True,exist_ok=True)
                        if target.exists() and target.read_bytes()!=raw:raise ValueError('父任务输入副本已变化')
                        target.write_bytes(raw)
                reference.write_text('上一条交办（历史资料，不是新授权）：\n'+parent['task']+'\n状态：'+parent['state']+'\n结果摘要：'+parent['summary']+'\n文件位置：'+json.dumps([str(Path('outputs')/parent['id']/Path(a['relative_path']).relative_to('outputs')) if parent['session_id']==sid else 'inputs/parent-'+parent['id']+'/'+a['name'] for a in parent['artifacts']],ensure_ascii=False),'utf-8')
                parent_note='\n上一条交办与状态在 '+str(reference.relative_to(workspace))+'；需要时读取。'
                if parent['session_id']!=sid:parent_note+='已验收父任务文件位于 inputs/parent-'+parent['id']+'/。'
            extra=await self.context_provider(job) if kind=='chat' and self.context_provider else ''
            prompt=('【QQ私聊输入】自然简短回应。\n'+extra+'\n'+job['task']) if kind=='chat' else ''
            if self.stopping or self.store.get(job['id'],job['scope'])['cancel']:
                finish(job['id'],'interrupted' if self.stopping else 'cancelled',error='发送前已停止，未向DSH提交本轮输入');return
            if kind!='chat':
                if execution is not None:prompt=execution.prompt
                else:raise ValueError('电脑任务必须由应用层提供ExecutionRequest')
            result=await self.channel.call(action='send',sessionId=sid,requestId=job['id'],text=prompt)
            if not result.get('accepted'):raise BridgeError('DSH未确认接收')
            (workspace/'.bluefish-context-initialized').touch()
            started=time.monotonic();cancelled=False;cancel_deadline=None;tools=-1
            while True:
                value=await self.channel.call(action='status',sessionId=sid,requestId=job['id']);run=value.get('run') or {}
                self.conversations.update(conversation['id'],job['scope'],mode=value['mode'])
                if value['mode']=='desktop' or run.get('state')=='handed_off':finish(job['id'],'handed_off',error='已切换DSH桌面接管，保留同一个会话；没有另起执行器。');return
                if run.get('tools',0)!=tools:
                    tools=run.get('tools',0);self.store.update(job['id'],f'DSH正在处理，本轮工具调用{tools}次',sid,tool_calls=tools)
                current=self.store.get(job['id'],job['scope'])
                if self.stopping or current['cancel'] or time.monotonic()-started>self.timeout:
                    if not cancelled:
                        await self.channel.call(action='cancel',sessionId=sid,requestId=job['id']);cancelled=True;cancel_deadline=time.monotonic()+20
                if run.get('state') not in ('running','admitting'):break
                if cancelled and time.monotonic()>cancel_deadline:raise BridgeError('取消结果尚未确认，请在DSH查看，不自动重跑')
                await asyncio.sleep(.5)
            if self.stopping:finish(job['id'],'interrupted',error='通道停止；DSH会话保留，不重跑');return
            if current['cancel'] or cancelled:finish(job['id'],'cancelled' if current['cancel'] else 'failed',error='已停止本轮DSH执行，保留会话和局部文件');return
            if run.get('state')!='completed':finish(job['id'],'failed',error='DSH没有确认本轮完成');return
            summary=self.clean(run.get('text',''));self.store.trace(job['id'],'assistant',summary)
            if kind=='chat':finish(job['id'],'completed',summary);return
            receipt={};manifest=out/'result.json'
            if manifest.is_file() and manifest.stat().st_size<20000:receipt=json.loads(manifest.read_text('utf-8'))
            if not isinstance(receipt,dict):raise ValueError('无效任务回执')
            # Retain immutable per-turn delivery snapshots while DSH keeps its working files.
            (snapshot/'outputs').mkdir(exist_ok=True)
            priorities=execution.priority if execution is not None else ()
            for artifact in artifacts_in(workspace,self.secrets,output_directory=out,priority=priorities):
                source=confined(workspace,workspace/artifact['relative_path'])
                if not source.is_relative_to(out.resolve()):continue
                destination=snapshot/'outputs'/source.relative_to(out.resolve());destination.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(source,destination)
            artifacts=artifacts_in(snapshot,self.secrets)
            valid=isinstance(receipt.get('summary'),str) and bool(receipt['summary'].strip()) and bool(verification_text(receipt)) and (receipt.get('completed') is True or receipt.get('status')=='partial') and receipt.get('status') in (None,'completed','partial')
            state=('partial' if receipt.get('status')=='partial' or receipt.get('remaining_tasks') else 'completed') if valid and artifacts else 'failed'
            summary=self.clean(str(receipt.get('summary') or summary)+'\n检查：'+str(receipt.get('verification') or '')+('\n资料限制：'+str(receipt['limitations']) if receipt.get('limitations') else ''))
            finish(job['id'],state,summary,error='' if state!='failed' else '本轮任务缺少可验证的完成回执和产物',artifacts=artifacts)
            if execution is not None:execution.result.receipt=receipt
        except asyncio.CancelledError:
            if sid:
                try:await self.channel.call(action='cancel',sessionId=sid,requestId=job['id'])
                except BridgeError:pass
            finish(job['id'],'interrupted',error='通道关闭，保留DSH会话；未自动重跑');raise
        except (BridgeError,ValueError,OSError) as exc:
            finish(job['id'],'interrupted',error=self.clean(str(exc))[:500]+'；请在DSH查看，不自动重发本轮输入')
        finally:self.current=None
    async def stop(self):
        self.stopping=True
        if self.current:
            try:await self.channel.call(action='cancel',sessionId=self.current[0],requestId=self.current[1])
            except BridgeError:pass
