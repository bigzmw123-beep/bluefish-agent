"""Transport-independent assistant coordination. Executors own tool execution only."""
import asyncio,time
from typing import Protocol
from .task_context import context
from .assistant import TERMINAL
from .projects import Projects


class Executor(Protocol):
    async def run_job(self, job): ...
    async def stop(self): ...


class AssistantCore:
    def __init__(self, store, conversations, default_executor='dsh_desktop',completion=None):
        self.store=store
        self.conversations=conversations
        self.default_executor=default_executor
        self.executors={}
        self.stopping=False
        self.active={}
        self.scheduler=None
        self.parallelism=1
        self.projects=Projects(store,conversations)
        from .task_completion import TaskCompletion
        self.completion=completion if completion is not None else TaskCompletion(store,conversations.workspaces)

    def register(self, name, executor):
        if not name or name in self.executors:
            raise ValueError('执行器名称为空或已注册')
        self.executors[name]=executor

    def submit(self, scope, request_key, text, title='', *, kind='task',
               conversation_id='', parent_id='', input_ids=None, acceptance=None,
               executor=None,origin='',schedule=None):
        # Authentication belongs to the adapter; scope remains mandatory and all
        # parent/input/conversation references are validated by the durable store.
        if not scope or not request_key or not isinstance(text,str) or not 1<=len(text.strip())<=6000 or kind not in ('chat','task'):
            raise ValueError('请求须包含作用域、稳定编号和有效内容类型')
        selected=executor or ('dialogue' if kind=='chat' and 'dialogue' in self.executors else self.default_executor)
        from .task_lifecycle import resolve_directive
        policy,reused=resolve_directive(self.store,scope,text,parent_id)
        if reused:return reused
        parent_id=policy['parent_id'] or parent_id
        if policy['mode']=='redo':
            original=context(self.store,parent_id)
            if acceptance is None:acceptance=original.get('acceptance',[])
        if selected not in self.executors:
            raise ValueError('执行器未注册，未创建请求')
        with self.store.db() as db:
            old=db.execute('SELECT id FROM jobs WHERE scope=? AND request_key=?',
                           (scope,request_key)).fetchone()
        previous=context(self.store,old['id']) if old else None
        if previous is not None:
            # Retries keep their original conversation, even after UI selection
            # changes. Store.create still rejects changed text/files/requirements.
            pinned=previous.get('conversation_id','')
            if conversation_id and conversation_id!=pinned:
                raise ValueError('重试不能替换请求的会话')
            if executor and executor!=previous.get('executor',self.default_executor):
                raise ValueError('重试不能替换执行器')
            conversation_id=pinned
            selected=previous.get('executor','')
        else:
            if parent_id:
                self.store.get(parent_id,scope)
                parent=context(self.store,parent_id)
                inherited=parent.get('conversation_id','')
                if inherited:
                    if conversation_id and conversation_id!=inherited:
                        raise ValueError('续办必须使用原任务会话')
                    conversation_id=inherited
            conversation_id=(self.conversations.get(conversation_id,scope)
                             if conversation_id else self.conversations.active(scope))['id']
        project_id=previous.get('project_id','') if previous is not None else self.projects.for_conversation(scope,conversation_id)['id']
        return self.store.create(scope,request_key,text,title,parent_id=parent_id,
                                 input_ids=input_ids,acceptance=acceptance,
                                 conversation_id=conversation_id,kind=kind,schedule=schedule,executor=selected,project_id=project_id,origin=origin,context_mode=policy['mode'] if policy['mode'] in ('fresh','followup','redo') else '')

    async def run_once(self):
        if self.stopping:return False
        if self.scheduler is None:
            job=self.store.claim()
            return await self._execute(job) if job else False
        with self.scheduler.lease() as lease:
            job=self.store.claim(lease)
            if not job:return False
            self.store.trace(job['id'],'scheduler',lease.summary(job))
            return await self._execute(job)

    async def _execute(self,job):
        name=context(self.store,job['id']).get('executor',self.default_executor)
        executor=self.executors.get(name)
        if executor is None:
            self.store.finish(job['id'],'failed',error='指定执行器不可用；未切换其他执行器')
            return True
        self.active[job["id"]]=executor
        try:
            await self._run_executor(job,executor)
        finally:
            self.active.pop(job["id"],None)
        return True

    async def _run_executor(self,job,executor):
        with self.store.db() as db:db.execute('INSERT INTO task_metrics(job,started) VALUES(?,?) ON CONFLICT(job) DO UPDATE SET started=excluded.started',(job['id'],time.time()))
        try:
            conv=context(self.store,job['id']).get('conversation_id')
            if conv:self.projects.append(job['scope'],conv,job['id']+':user','user',job['task'])
            await executor.run_job(job)
            if self.store.get(job['id'],job['scope'])['state'] not in TERMINAL:
                self.store.finish(job['id'],'interrupted',error='执行器未返回终态；不自动重试')
        except asyncio.CancelledError:
            self.store.finish(job['id'],'interrupted',error='助理核心停止；不自动重试')
            raise
        except Exception as exc:
            # Unknown side effects must never trigger fallback to another executor.
            self.store.finish(job['id'],'interrupted',error='执行器异常：'+type(exc).__name__+'；不自动重试')
        finally:
            with self.store.db() as db:db.execute('UPDATE task_metrics SET finished=? WHERE job=?',(time.time(),job['id']))
            final=self.store.get(job['id'],job['scope'])
            try:self.completion.record(job,final)
            except Exception:self.store.trace(job['id'],'completion_error','归档扩展未完成，任务结果保留，不重复执行')
            conv=context(self.store,job['id']).get('conversation_id')
            if conv:
                text=final['summary'] if final['state']=='completed' else '【任务状态 '+final['state']+'】'+(final['summary'] or final['error'])
                self.projects.append(job['scope'],conv,job['id']+':assistant','assistant',text[:6000])

    async def run(self):
        async def worker():
            while not self.stopping:
                if not await self.run_once():await asyncio.sleep(.5)
        async with asyncio.TaskGroup() as pool:
            for _ in range(self.parallelism):pool.create_task(worker())

    async def stop(self):
        self.stopping=True
        workers={id(w):w for w in self.active.values()}
        await asyncio.gather(*(w.stop() for w in workers.values()))
