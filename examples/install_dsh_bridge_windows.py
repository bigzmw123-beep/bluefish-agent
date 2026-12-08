"""Install a backend-only DSH Desktop plugin through the supported user patch layer."""
from pathlib import Path
import argparse,json,secrets,shutil,time,hashlib,py_compile

def install(root,home):
    root=Path(root);home=Path(home);repository=Path(__file__).resolve().parents[1]
    directory=root/'BlueFish/data/plugins/local.bluefish-assistant';directory.mkdir(parents=True,exist_ok=True)
    token=directory/'desktop-channel-token'
    if not token.exists():token.write_text(secrets.token_urlsafe(36),'utf-8')
    target=root/'app/integrations/dsh_bridge';target.mkdir(parents=True,exist_ok=True)
    for name in ('index.mjs','package.json'):shutil.copy2(repository/'integrations/dsh_bridge'/name,target/name)
    build=hashlib.sha256((target/'index.mjs').read_bytes()).hexdigest()[:12]
    module=target/('bridge-'+build+'.mjs');shutil.copy2(target/'index.mjs',module)
    config={'port':8772,'directory':str(directory).replace('\\','/'),'workspaces':str(root/'workspaces/assistant').replace('\\','/'),'tokenFile':str(token).replace('\\','/')}
    backup=root/'backups/engineering'/('dsh-channel-'+time.strftime('%Y%m%d-%H%M%S'));backup.mkdir(parents=True,exist_ok=True)
    patch=home/'profiles/desktop/cordis.patch.yml'
    if not patch.exists():raise ValueError('请先安装并打开DSH桌面端，初始化desktop profile')
    shutil.copy2(patch,backup/'cordis.patch.yml')
    text=patch.read_text('utf-8');start='# bluefish desktop channel begin';end='# bluefish desktop channel end'
    if start in text:
        a=text.index(start);b=text.index(end,a)+len(end);text=text[:a]+text[b:]
    text+='\n'+start+'\n- insert:\n    - id: bluefish-desktop-channel-'+build+'\n      name: '+json.dumps(module.as_uri())+'\n      config: '+json.dumps(config)+'\n'+end+'\n'
    patch.write_text(text,'utf-8')
    settings={'engine':'desktop-bridge','url':'http://127.0.0.1:8772/v1/channel','token_file':str(token),'dsh_home':str(home),'build':module.name}
    (root/'app/integrations/dsh-channel.json').write_text(json.dumps(settings,indent=2),'utf-8')
    control=root/'app/services/bluefish_control.py';text=control.read_text('utf-8');shutil.copy2(control,backup/'bluefish_control.py')
    if 'from bluefish_agent.desktop_runtime import ensure_running' not in text:
        text=text.replace('def start_services():','def start_services():\n    from bluefish_agent.desktop_runtime import ensure_running\n    ensure_running(ROOT)')
        control.write_text(text,'utf-8');py_compile.compile(str(control),doraise=True)
    frontend=root/'app/panel/static/app.js';text=frontend.read_text('utf-8');shutil.copy2(frontend,backup/'app.js')
    text=text.replace("'停止肥鱼'","'停止QQ通道'");frontend.write_text(text,'utf-8')
    print('Installed backend-only Desktop channel plugin; profile backup:',backup)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--home',default=str(Path.home()/'.dsh'));a=p.parse_args();install(a.root,a.home)
