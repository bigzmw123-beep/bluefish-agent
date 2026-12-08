"""Start the user's normal DSH application when starting the QQ channel."""
from pathlib import Path
import json,os,subprocess,tomllib

def ensure_running(root):
    root=Path(root);settings=root/'app/integrations/dsh-channel.json';config=root/'BlueFish/plugins/bluefish_assistant/config.toml'
    if not settings.exists() or not config.exists() or not tomllib.loads(config.read_text('utf-8')).get('plugin',{}).get('desktop_runtime',True):return {'required':False}
    import psutil
    executable=Path(json.loads((root/'app/integrations/assistant.json').read_text('utf-8'))['command'][0])
    if executable.name!='DeepSeek Harness.exe' or not executable.is_file():raise ValueError('未找到DSH桌面端，请先修复执行器路径')
    for process in psutil.process_iter(['exe']):
        try:
            if Path(process.info['exe'] or '')==executable:return {'required':True,'already_running':True}
        except psutil.Error:pass
    env={k:v for k,v in os.environ.items() if k not in ('ELECTRON_RUN_AS_NODE','DSH_HOME','DEEPSEEK_API_KEY')}
    subprocess.Popen([str(executable)],cwd=root,env=env,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
    return {'required':True,'launch_requested':True}
