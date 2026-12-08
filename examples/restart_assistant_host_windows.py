"""Restart only the configured MaiBot host, preserving QQ/DSH and paused goals."""
from pathlib import Path
import argparse,sys,sqlite3,time,urllib.request,json

def restart(root):
    import psutil
    root=Path(root).resolve();database=root/'BlueFish/data/plugins/local.bluefish-assistant/jobs.sqlite3'
    with sqlite3.connect(database) as db:
        if db.execute("SELECT 1 FROM jobs WHERE state IN ('running','cancelling') LIMIT 1").fetchone():raise RuntimeError('An assistant task is active; no restart performed')
        if db.execute("SELECT 1 FROM goals WHERE state IN ('active','draft','planning') LIMIT 1").fetchone():raise RuntimeError('A goal is active; pause it first')
    sys.path.insert(0,str(root))
    from app.services import bluefish_control as control
    if Path(control.ROOT).resolve()!=root:raise ValueError('Deployment service root mismatch')
    targets={}
    for process in control.backend_processes():
        try:
            if process.name().lower()!='python.exe':continue
            targets[process.pid]=process
            for child in process.children(recursive=True):targets[child.pid]=child
        except psutil.NoSuchProcess:continue
    if not targets:raise RuntimeError('No verified host process found')
    for process in targets.values():
        try:process.terminate()
        except psutil.NoSuchProcess:pass
    _,alive=psutil.wait_procs(list(targets.values()),timeout=5)
    for process in alive:
        try:process.kill()
        except psutil.NoSuchProcess:pass
    psutil.wait_procs(alive,timeout=3);control.start_services()
    token=(root/'BlueFish/data/plugins/local.bluefish-software/bridge-token').read_text().strip()
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(60):
        try:
            req=urllib.request.Request('http://127.0.0.1:8771/v1/call',json.dumps({'operation':'bluefish_assistant_task','arguments':{'action':'health'}}).encode(),headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
            with opener.open(req,timeout=2) as r:ready=json.load(r).get('success')
            if ready:return
        except OSError:pass
        time.sleep(1)
    raise RuntimeError('Host did not become ready')

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);a=p.parse_args();restart(a.root);print('Verified assistant host restarted; QQ and DSH processes preserved')
