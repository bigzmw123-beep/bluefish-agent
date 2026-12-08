"""Owner desktop task board; delegates creation/control to the authenticated hub."""
import asyncio,hashlib,json,secrets,urllib.parse
from pathlib import Path

def register(app,root):
    from aiohttp import web,ClientSession,ClientTimeout
    from .assistant import JobStore,confined
    root=Path(root);directory=root/'BlueFish/data/plugins/local.bluefish-assistant'
    from .qq_login import Login
    login=Login(root)
    async def login_status(request):
        if request.method=='POST':
            status=await login.status()
            if not status.get('isLogin'):await login.call('RefreshQRcode')
        return web.json_response(await login.status())
    async def login_qr(request):
        return web.Response(body=await login.image(),content_type='image/svg+xml',headers={'Cache-Control':'no-store'})
    async def board(request):
        if request.method=='GET':
            if not (directory/'jobs.sqlite3').exists():return web.json_response({'available':False})
            store=JobStore(directory)
            from .projects import Projects
            from .shared_sessions import Conversations
            projects=Projects(store,Conversations(store,root/'workspaces/assistant'))
            def snapshot():
                jobs=store.list()
                from .computer_workflows import Workflows
                workflows=Workflows(store)
                for job in jobs:job['workflow']=workflows.get(job['id'],job['scope'])
                with store.db() as db:
                    for job in jobs:
                        spec=db.execute('SELECT data FROM task_context WHERE job=?',(job['id'],)).fetchone()
                        job['conversation_id']=json.loads(spec[0]).get('conversation_id','') if spec else ''
                        job['notifications']=[dict(row) for row in db.execute('SELECT kind,state FROM events WHERE job=? ORDER BY id',(job['id'],))]
                return jobs
            with store.db() as db:
                conversations=projects.board_conversations()
                project_rows=[dict(r) for r in db.execute('SELECT id,name,brief,updated FROM assistant_projects ORDER BY updated DESC')]
            from .goals import Goals
            from .assistant_core import AssistantCore
            supervisor=Goals(AssistantCore(store,projects.conversations))
            with store.db() as db:goal_rows=[supervisor.get(r['scope'],r['id']) for r in db.execute('SELECT id,scope FROM goals ORDER BY updated DESC LIMIT 30')]
            return web.json_response({'available':True,'goals':goal_rows,'projects':project_rows,'conversations':conversations,'jobs':await asyncio.to_thread(snapshot),'notifications':store.event_counts(),'workspace_root':str(root/'workspaces/assistant'),'data_path':str(directory),'note':'BlueFish核心管理对话、项目与路由；DSH执行复杂电脑任务。完成与QQ送达分别记录。'})
        body=await request.json();arguments={k:v for k,v in body.items() if k in ('action','task','title','task_id','request_key','parent_id','input_ids','acceptance','conversation_id','project_id','brief','goal_id','plan_hash','position','max_tasks','window_seconds','due')}
        if len(arguments)!=len(body):raise ValueError('不支持的任务参数')
        if arguments.get('action')=='create' and not arguments.get('request_key'):arguments['request_key']='panel-'+secrets.token_hex(16)
        token=(root/'BlueFish/data/plugins/local.bluefish-software/bridge-token').read_text('utf-8').strip()
        async with ClientSession(trust_env=False,timeout=ClientTimeout(total=12)) as client:
            async with client.post('http://127.0.0.1:8771/v1/call',headers={'Authorization':'Bearer '+token},json={'operation':'bluefish_assistant_task','arguments':arguments}) as response:
                value=await response.json()
                return web.json_response(value,status=response.status)
    async def release(request):
        arguments=await request.json()
        token=(directory.parent/'local.bluefish-software/bridge-token').read_text('utf-8').strip()
        async with ClientSession(trust_env=False,timeout=ClientTimeout(total=180)) as client:
            async with client.post('http://127.0.0.1:8771/v1/call',headers={'Authorization':'Bearer '+token},json={'operation':'bluefish_repository_release','arguments':arguments}) as response:
                return web.json_response(await response.json(),status=response.status)
    async def conversation(request):
        store=JobStore(directory);identity=request.match_info['job']
        jobs={j['id']:j for j in store.list(limit=100)}
        if identity not in jobs:raise web.HTTPNotFound()
        job=jobs[identity]
        if request.method=='POST':
            from .dsh_history import publish
            from .task_context import context
            spec=context(store,identity)
            value={'synced':True,'shared_session':True,'session_id':job['session_id'],'note':'实时共享会话，无需复制历史'} if spec.get('conversation_id') else await asyncio.to_thread(publish,store,identity,job['scope'])
            body=await request.json()
            if body.get('open_desktop') is True:
                import os,subprocess
                settings=json.loads((root/'app/integrations/assistant.json').read_text('utf-8'))
                executable=Path(settings['command'][0])
                if executable.name!='DeepSeek Harness.exe' or not executable.is_file():raise ValueError('未找到已安装的DSH桌面端')
                env={k:v for k,v in os.environ.items() if k not in ('DSH_HOME','ELECTRON_RUN_AS_NODE','DEEPSEEK_API_KEY')}
                subprocess.Popen([str(executable)],env=env,cwd=root,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
                value['desktop_launch_requested']=True
            return web.json_response(value)
        return web.json_response(await asyncio.to_thread(store.conversation,identity,job['scope']))
    async def repository_patch(request):
        from .repository_delivery import Repositories
        store=JobStore(directory);repositories=Repositories(store,root/'workspaces/assistant')
        with store.db() as db:row=db.execute('SELECT r.scope,r.project,d.sha256,d.bytes FROM repository_workspaces r JOIN repository_deliveries d ON d.workspace=r.id WHERE d.id=?',(request.match_info['delivery'],)).fetchone()
        if not row:raise web.HTTPNotFound()
        path=repositories.patch(row['scope'],row['project'],request.match_info['delivery'])
        raw=await asyncio.to_thread(path.read_bytes)
        if len(raw)!=row['bytes'] or hashlib.sha256(raw).hexdigest()!=row['sha256']:raise ValueError('补丁已变化')
        return web.Response(body=raw,headers={'Content-Type':'application/octet-stream','Content-Disposition':'attachment; filename="changes.patch"'})
    async def session_history(request):
        from .shared_sessions import Conversations,DesktopChannel
        store=JobStore(directory);identity=request.match_info['conversation']
        with store.db() as db:row=db.execute('SELECT scope FROM shared_conversations WHERE id=?',(identity,)).fetchone()
        if not row:raise web.HTTPNotFound()
        conv=Conversations(store,root/'workspaces/assistant').get(identity,row['scope'])
        if not conv['session_id']:return web.json_response({'events':[],'note':'等待首次输入'})
        channel=DesktopChannel(json.loads((root/'app/integrations/dsh-channel.json').read_text('utf-8')))
        return web.json_response(await channel.call(action='events',sessionId=conv['session_id'],cursor=max(0,int(request.query.get('cursor','0')))))
    async def artifact(request):
        store=JobStore(directory);identity=request.match_info['job']
        jobs={j['id']:j for j in store.list(limit=100)}
        if identity not in jobs:raise web.HTTPNotFound()
        job=jobs[identity];index=int(request.match_info['index']);items=job['artifacts']
        if not 0<=index<len(items):raise web.HTTPNotFound()
        item=items[index];workspace=root/'workspaces/assistant'/identity;file=confined(workspace,workspace/item['relative_path'])
        if not file.is_file() or file.stat().st_size>10*1024*1024:raise web.HTTPNotFound()
        raw=await asyncio.to_thread(file.read_bytes)
        if hashlib.sha256(raw).hexdigest()!=item['sha256']:raise ValueError('文件已变化，未提供下载')
        return web.Response(body=raw,headers={'Content-Type':'application/octet-stream','Content-Disposition':"attachment; filename*=UTF-8''"+urllib.parse.quote(item['name'],safe='')})
    app.add_routes([web.post('/api/assistant/release',release),web.get('/api/assistant/repository/{delivery}/patch',repository_patch),web.get('/api/assistant',board),web.post('/api/assistant',board),web.get('/api/assistant/session/{conversation}',session_history),web.get('/api/assistant/qq-qr',login_qr),web.get('/api/assistant/qq-login',login_status),web.post('/api/assistant/qq-login',login_status),web.get('/api/assistant/artifact/{job}/{index}',artifact),web.get('/api/assistant/conversation/{job}',conversation),web.post('/api/assistant/history/{job}',conversation)])
