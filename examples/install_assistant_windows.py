"""Install QQ/DSH adapter and task board. Never copies or prints model/QQ credentials."""
import argparse,json,shutil,time,py_compile,re
from pathlib import Path

CAPABILITY={
 'software':'computer','name':'bluefish_assistant_task','description':'管理员电脑任务助手：create后台交给DSH在独立目录处理文档、文件和代码，followup关联续改，create_with_file接收管理员近期QQ文件，list/status查状态和结果，cancel停止；文件与回执发回管理员私聊。此MCP入口由客户端明确提供task和稳定request_key。只读任务状态可用health。',
 'parameters':{'type':'object','properties':{'action':{'type':'string','enum':['create','chat','followup','create_with_file','list','status','cancel','health','ping','conversations','conversation_status','new_conversation','select_conversation','desktop_takeover','qq_takeover','projects','create_project','select_project','update_project','context','goal_create','goal_list','goal_status','goal_start','goal_resume','goal_pause','goal_stop','goal_cancel','goal_replan','goal_approve','pipeline_create','pipeline_repair','repo_prepare','repo_status','repo_diff','repo_deliver']},'task':{'type':'string','maxLength':6000},'title':{'type':'string','maxLength':80},'task_id':{'type':'string'},'request_key':{'type':'string','maxLength':200},'parent_id':{'type':'string'},'conversation_id':{'type':'string'},'goal_id':{'type':'string'},'plan_hash':{'type':'string'},'position':{'type':'integer'},'max_tasks':{'type':'integer','minimum':1,'maximum':20},'window_seconds':{'type':'integer','minimum':60,'maximum':2592000},'due':{'type':'number','minimum':0},'project_id':{'type':'string'},'brief':{'type':'string','maxLength':4000},'input_ids':{'type':'array','items':{'type':'string'},'maxItems':5},'acceptance':{'type':'array','items':{'type':'object'},'maxItems':10}},'required':['action'],'additionalProperties':False},
 'endpoint':'bluefish.provider.assistant','method':'operate'
}

from bluefish_agent.release_capability import CAPABILITY as RELEASE_CAPABILITY

def install(root,dsh_root):
    root=Path(root);dsh_root=Path(dsh_root)
    if not (dsh_root/'DeepSeek Harness.exe').is_file() or not (dsh_root/'resources/app.asar').is_file():raise ValueError('未找到已安装的DSH桌面运行时')
    repository=Path(__file__).resolve().parents[1];backup=root/'backups/engineering'/('assistant-v4-'+time.strftime('%Y%m%d-%H%M%S'));backup.mkdir(parents=True)
    target=root/'BlueFish/plugins/bluefish_assistant';target.mkdir(exist_ok=True)
    for name in ('plugin.py','_manifest.json','config.toml'):
        path=target/name
        if path.exists():shutil.copy2(path,backup/('assistant-'+name))
        if name=='config.toml' and path.exists():
            text=path.read_text('utf-8');section=re.search(r'(?m)^\[plugin\]\s*$',text)
            if section:
                start=section.end();match=re.search(r'(?m)^\[',text[start:]);end=start+match.start() if match else len(text)
                additions=''.join('\n'+key+' = true\n' for key in ('desktop_runtime','owner_chat_channel') if not re.search(r'(?m)^'+key+r'\s*=',text[start:end]))
                text=text[:end]+additions+text[end:];path.write_text(text,'utf-8')
            continue
        shutil.copy2(repository/'integrations/maibot_assistant'/name,path)
    py_compile.compile(str(target/'plugin.py'),doraise=True)
    memory=root/'BlueFish/plugins/bluefish_memory/plugin.py';text=memory.read_text('utf-8');shutil.copy2(memory,backup/'memory-plugin.py')
    if 'from bluefish_agent.host import recent_messages' not in text:text='from bluefish_agent.host import recent_messages\n'+text
    text=text.replace('await self.ctx.message.get_recent(scope, limit=self.config.plugin.recent_messages, hours=168)','await recent_messages(self.ctx, scope, limit=self.config.plugin.recent_messages, hours=168)')
    if 'from bluefish_agent.channel import original_message' not in text:text='from bluefish_agent.channel import original_message\n'+text
    if 'message=original_message(message)' not in text:text=text.replace('    async def _archive(self, message):','    async def _archive(self, message):\n        message=original_message(message)')
    memory.write_text(text,'utf-8');py_compile.compile(str(memory),doraise=True)
    data=root/'BlueFish/data/plugins/local.bluefish-assistant';data.mkdir(parents=True,exist_ok=True)
    (root/'workspaces/assistant').mkdir(parents=True,exist_ok=True)
    overlay=data/'profile.patch.yml';overlay.write_text('''- id: approval
  config:
    policy: never
- id: permission
  config:
    presets:
      workspace-write:
        sandbox: workspace-write
        approval: never
      read-only:
        sandbox: read-only
        approval: never
''','utf-8')
    config={'engine':'DSH headless','command':[str(dsh_root/'DeepSeek Harness.exe'),'--expose-internals',str(dsh_root/'resources/app.asar/dsh/node_modules/@deepseek-ai/dsh-desktop-host/lib/cli.js')],'workspaces':str(root/'workspaces/assistant'),'overlay':str(overlay)}
    (root/'app/integrations/assistant.json').write_text(json.dumps(config,ensure_ascii=False,indent=2),'utf-8')
    catalogue=root/'app/integrations/capabilities.json';shutil.copy2(catalogue,backup/'capabilities.json');tools=json.loads(catalogue.read_text('utf-8'));tools=[i for i in tools if i['name'] not in (CAPABILITY['name'],RELEASE_CAPABILITY['name'])]+[CAPABILITY,RELEASE_CAPABILITY];catalogue.write_text(json.dumps(tools,ensure_ascii=False,indent=2),'utf-8')
    server=root/'app/panel/server.py';text=server.read_text('utf-8');shutil.copy2(server,backup/'server.py')
    if 'from bluefish_agent.assistant_web import register as register_assistant' not in text:
        marker='    register(app,root)';assert marker in text;text=text.replace(marker,marker+'\n    from bluefish_agent.assistant_web import register as register_assistant\n    register_assistant(app,root)')
    text=text.replace("'engineering.js','style.css'","'engineering.js','assistant.js','style.css'");server.write_text(text,'utf-8');py_compile.compile(str(server),doraise=True)
    frontend=root/'app/panel/static';shutil.copy2(repository/'examples/assistant.js',frontend/'assistant.js')
    app=frontend/'app.js';text=app.read_text('utf-8');shutil.copy2(app,backup/'app.js')
    if "state.tab==='assistant'?assistantView()" not in text:
        marker="state.tab==='engineering'?engineeringView():";assert marker in text;text=text.replace(marker,marker+"state.tab==='assistant'?assistantView():")
    app.write_text(text,'utf-8');index=frontend/'index.html';text=index.read_text('utf-8');shutil.copy2(index,backup/'index.html')
    if '/static/assistant.js' not in text:text=text.replace('</head>','<script src="/static/assistant.js" defer></script></head>')
    index.write_text(text,'utf-8');print('Installed assistant task plugin, computer MCP capability and desktop task board; backup:',backup)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--dsh-root',required=True);args=p.parse_args();install(args.root,args.dsh_root)
