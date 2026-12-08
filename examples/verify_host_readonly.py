"""Current Windows installation only. Block inbound chats and automatic publishing.
Always stop the initially-stopped backend and restore exact original configuration.
No private message, group message, Qzone mutation or game-review write is tested here.
"""
from pathlib import Path
import json,subprocess,time,sys,os
import requests,tomlkit

ROOT=Path(os.environ.get('BLUEFISH_ROOT','D:/QQ-AI'));PYTHON=ROOT/'MaiBot/.venv/Scripts/python.exe'
def control(action):
    result=subprocess.run([str(PYTHON),'-B',str(ROOT/'bluefish_control.py'),action],capture_output=True,timeout=40,creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:raise RuntimeError('Backend control failed: '+action)
    return json.loads(result.stdout.decode('utf-8-sig'))

def main():
    initial=control('status')
    if initial['processes']:raise RuntimeError('Backend already running; refusing to interrupt a live conversation')
    report={'mode':'actual host and adapter, read-only, inbound chats blocked','writes_sent':0,'initial_status':initial}
    edited={};http=requests.Session();http.trust_env=False
    configurations={
      'BlueFish/plugins/napcat_adapter/config.toml':{'chat':{'group_list_type':'whitelist','group_list':[],'private_list_type':'whitelist','private_list':[]}},
      'BlueFish/plugins/bluefish_routine/config.toml':{'plugin':{'enabled':False}},
      'BlueFish/plugins/bluefish_social/config.toml':{'plugin':{'auto_reply_enabled':False}},
      'BlueFish/plugins/bluefish_skills/config.toml':{'plugin':{'spontaneous_meme_probability':0.0}},
      'BlueFish/plugins/bluefish_douyin/config.toml':{'plugin':{'enabled':False}}}
    evidence=Path('bluefish-agent/artifacts/host-readonly');evidence.mkdir(parents=True,exist_ok=True)
    backup=ROOT/'backups/host-readonly'/time.strftime('%Y%m%d-%H%M%S');backup.mkdir(parents=True)
    try:
        for name,changes in configurations.items():
            path=ROOT/name;raw=path.read_bytes();doc=tomlkit.parse(raw.decode('utf-8'))
            saved=backup/name;saved.parent.mkdir(parents=True,exist_ok=True);saved.write_bytes(raw)
            for section,values in changes.items():doc[section].update(values)
            modified=tomlkit.dumps(doc).encode('utf-8');path.write_bytes(modified);edited[path]=(raw,modified)
        control('start');start=time.monotonic()
        for _ in range(90):
            key=ROOT/'BlueFish/data/plugins/local.bluefish-software/bridge-token'
            try:
                if key.exists():
                    response=http.post('http://127.0.0.1:8771/v1/call',headers={'Authorization':'Bearer '+key.read_text('utf-8').strip()},json={'operation':'bluefish_view_profile','arguments':{'qq':os.environ['BLUEFISH_TEST_SELF_QQ']}},timeout=6)
                    if response.status_code==200:
                        data=response.json();report['gateway_http']=200;report['profile_read_success']=bool(data.get('success'));report['profile_error']=data.get('error','')[:160];break
            except requests.RequestException:pass
            time.sleep(1)
        else:report['gateway_http']='not ready within bounded wait'
        if report.get('gateway_http')==200:
            response=http.post('http://127.0.0.1:8771/v1/call',headers={'Authorization':'Bearer '+key.read_text('utf-8').strip()},json={'operation':'bluefish_game_review_task','arguments':{'action':'create','query':'根据最近保存的德州扑克真实记录生成简短复盘，缺少过程请说明。'}},timeout=235)
            data=response.json()
            report['host_review_http']=response.status_code
            report['host_review_state']=data.get('state')
            report['host_review_success']=data.get('success')
            report['host_review_task_id']=data.get('task_id')
            report['host_review_steps']=data.get('steps',[])
            report['host_review_error_type']=data.get('error')
            report['local_review_artifact_and_memory_write']=bool(data.get('success') and data.get('state')=='done')
        report['startup_elapsed_seconds']=round(time.monotonic()-start,2)
        # NapCat local login status, no credential or account details in report.
        try:
            sys.path.insert(0,str(ROOT));from app.services.bluefish_login import LocalConnection
            report['qq_logged_in']=bool(LocalConnection().call('/QQLogin/CheckLoginStatus').get('isLogin'))
        except Exception:report['qq_logged_in']='not confirmed'
        report['backend_status']=control('status')
    except Exception as error:report['error_type']=type(error).__name__
    finally:
        try:report['final_status']=control('stop')
        except Exception as error:report['stop_error']=type(error).__name__
        conflicts=[]
        for path,(raw,modified) in edited.items():
            if path.read_bytes()!=modified:conflicts.append(str(path.relative_to(ROOT)));continue
            path.write_bytes(raw)
        report['configuration_restore_conflicts']=conflicts
        report['restored_configuration_count']=len(edited)-len(conflicts)
        (evidence/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8')
        print(json.dumps(report,ensure_ascii=False))

if __name__=='__main__':main()
