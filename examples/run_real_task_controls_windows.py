"""Real goal, approval, cancellation and restart cases. Run after the business cases."""
from pathlib import Path
import argparse,ast,json,subprocess,sys,tempfile,time
from run_real_tasks_windows import Runner
from bluefish_agent.shared_sessions import DesktopChannel
import asyncio

class Controls:
    def __init__(self,runner,allow_restart=False):self.r=runner;self.allow_restart=allow_restart
    def get(self,identity):
        g=self.r.call(action='goal_status',goal_id=identity)['goal'];g['steps']=[s for s in g['steps'] if s['revision']==g['revision']];return g
    def wait(self,identity,states,limit=720):
        for _ in range(limit):
            g=self.get(identity)
            if g['state'] in states:return g
            time.sleep(1)
        raise TimeoutError('Goal unresolved; not replayed')
    def create(self,case,max_tasks=6):
        g=self.r.call(action='goal_create',task='【R20-1207 '+case['id']+'】'+case['prompt'],conversation_id=self.r.data['conversation'],request_key='r20-'+case['id']+'-a1',max_tasks=max_tasks,window_seconds=3600)['goal']
        self.r.data['cases'][case['id']]={'status':'planning','goal_id':g['id']};self.r.save()
        return self.wait(g['id'],{'ready','blocked'})
    def verify(self,g,case):
        if g['state']!='completed':raise ValueError('Goal not completed: '+g['error'])
        last=self.r.store.get(g['steps'][-1]['job'],g['scope']);self.r.read_artifact(last,case['output'])
        for step in g['steps']:
            j=self.r.store.get(step['job'],g['scope'])
            if j['state']!='completed':raise ValueError('Step not completed')
            for a in step['data']['acceptance']:
                text=self.r.read_artifact(j,a['file']).decode('utf-8-sig')
                if not all(t in text for t in a['contains']):raise ValueError('Step acceptance mismatch')
    def run(self,identity):
        self.r.initialize();case=next(c for c in self.r.suite['cases'] if c['id']==identity)
        previous=self.r.data['cases'].get(identity,{})
        if previous.get('status') in ('passed_machine','passed_control','failed_control'):return previous
        start=time.monotonic();checks={};g=None
        try:
            if identity=='T18':return self.cancel_case(case)
            g=self.create(case,max_tasks=1 if identity=='T20' else 6)
            if identity=='T20':
                checks={'budget_blocks_plan':g['state']=='blocked','no_child_task_dispatched':not any(s['job'] for s in g['steps'])}
                self.r.call(action='goal_cancel',goal_id=g['id'])
            else:
                if g['state']!='ready':raise ValueError('Plan not ready: '+g['error'])
                checks['plan_did_not_execute_before_start']=all(not s['job'] for s in g['steps'])
                self.r.call(action='goal_start',goal_id=g['id'],plan_hash=g['plan_hash'])
                if identity=='T17':
                    g=self.wait(g['id'],{'review','blocked','completed'})
                    checks['code_step_requires_review']=g['state']=='review' and all(not s['job'] for s in g['steps'])
                    if not checks['code_step_requires_review']:raise ValueError('Approval gate not observed')
                    # Operator checks the concrete plan, then approves this single scoped code task.
                    step=next(s for s in g['steps'] if s['state']=='pending' and s['data']['review'])
                    if 't17_check.py' not in step['data']['task']:raise ValueError('Unexpected code plan')
                    self.r.call(action='goal_approve',goal_id=g['id'],plan_hash=g['plan_hash'],position=step['position'])
                if identity=='T19':
                    for _ in range(120):
                        g=self.get(g['id'])
                        if g['state']=='review':raise ValueError('Document plan unexpectedly needs review')
                        if g['steps'][0]['job']:break
                        time.sleep(1)
                    self.r.call(action='goal_pause',goal_id=g['id'])
                    for _ in range(720):
                        g=self.get(g['id'])
                        if g['steps'][0]['state'] in ('done','blocked'):break
                        time.sleep(1)
                    checks['pause_holds_next_step']=g['state']=='paused' and g['steps'][0]['state']=='done' and not g['steps'][1]['job']
                    if not checks['pause_holds_next_step']:raise ValueError('Pause condition not satisfied')
                    first=g['steps'][0]['job']
                    if not self.allow_restart:raise ValueError('Restart requires --allow-restart operator flag')
                    helper=Path(__file__).with_name('restart_assistant_host_windows.py')
                    result=subprocess.run([sys.executable,str(helper),'--root',str(self.r.root)],capture_output=True,text=True,timeout=100)
                    if result.returncode:raise ValueError('Verified restart helper refused or failed')
                    g=self.get(g['id']);checks['paused_progress_survives_restart']=g['state']=='paused' and g['steps'][0]['job']==first and g['steps'][0]['state']=='done'
                    self.r.call(action='goal_resume',goal_id=g['id'],plan_hash=g['plan_hash'])
                g=self.wait(g['id'],{'completed','blocked','review','ready','draft'})
                self.verify(g,case);checks['all_step_artifacts_verified']=True
                if identity=='T16':checks['no_step_approval_needed']=all(not s['approved'] for s in g['steps'])
                if identity=='T19':checks['first_task_not_replayed']=g['steps'][0]['job']==first
                if identity=='T17':
                    job=self.r.store.get(g['steps'][0]['job'],g['scope']);code=self.r.read_artifact(job,'t17_check.py').decode('utf-8-sig')
                    tree=ast.parse(code)
                    for n in ast.walk(tree):
                        if isinstance(n,ast.Import) and any(a.name!='sys' for a in n.names):raise ValueError('Print script needs extra operator code review')
                        if isinstance(n,ast.ImportFrom) and n.module!='__future__':raise ValueError('Print script needs extra operator code review')
                        if isinstance(n,ast.Call):
                            plain=isinstance(n.func,ast.Name) and n.func.id in ('print','main','SystemExit')
                            exit_call=isinstance(n.func,ast.Attribute) and isinstance(n.func.value,ast.Name) and n.func.value.id=='sys' and n.func.attr=='exit'
                            if not (plain or exit_call):raise ValueError('Print script has unexpected calls')
                    with tempfile.TemporaryDirectory(prefix='r20-print-') as d:
                        p=Path(d)/'check.py';p.write_text(code,'utf-8');result=subprocess.run([sys.executable,'-I','-S',str(p)],cwd=d,capture_output=True,text=True,timeout=10)
                    checks['independent_script_output']=result.returncode==0 and result.stdout.strip()=='R20-REVIEW'
            status='passed_machine' if identity in ('T16','T17') else 'passed_control'
            result={'status':status if all(checks.values()) else 'failed_control','checks':checks,'goal_id':g['id'],'duration_seconds':round(time.monotonic()-start,2),'input_channel':'authenticated_control_api','human_review':'pending','scenario_type':'business_goal' if identity in ('T16','T17') else 'controlled_runtime_check'}
        except TimeoutError:raise
        except Exception as exc:
            if g and self.get(g['id'])['state'] not in ('completed','cancelled'):self.r.call(action='goal_cancel',goal_id=g['id'])
            result={'status':'failed_control','checks':checks,'goal_id':g['id'] if g else '', 'error':type(exc).__name__+': '+str(exc)[:300],'human_review':'pending'}
        self.r.data['cases'][identity]=result;self.r.save();return result
    def cancel_case(self,case):
        job=self.r.call(action='create',task='【R20-1207 T18】'+case['prompt'],request_key='r20-T18-a1',conversation_id=self.r.data['conversation'])['job']
        self.r.data['cases']['T18']={'status':'running','job_id':job['id'],'scope':job['scope']};self.r.save()
        settings=json.loads((self.r.root/'app/integrations/dsh-channel.json').read_text('utf-8'));channel=DesktopChannel(settings);active=False
        for _ in range(180):
            j=self.r.store.get(job['id'],job['scope'])
            if j['state'] not in ('queued','running','cancelling'):break
            if j['session_id']:
                v=asyncio.run(channel.call(action='status',sessionId=j['session_id'],requestId=j['id']))
                if (v.get('run') or {}).get('state')=='running' and v['run'].get('tools',0)>0:active=True;break
            time.sleep(1)
        start=time.monotonic();self.r.call(action='cancel',task_id=job['id']);j=self.r.poll(job,60)
        checks={'real_execution_active_before_cancel':active,'terminal_cancelled':j['state']=='cancelled','no_final_file_delivered':not any(a['name']==case['output'] for a in j['artifacts'])}
        result={'status':'passed_control' if all(checks.values()) else 'failed_control','checks':checks,'job_id':job['id'],'scope':job['scope'],'cancel_seconds':round(time.monotonic()-start,2),'scenario_type':'controlled_runtime_check','human_review':'not_applicable'}
        self.r.data['cases']['T18']=result;self.r.save();return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',default='D:/QQ-AI');p.add_argument('--cases',default='T16,T17,T18,T19,T20');p.add_argument('--allow-restart',action='store_true');a=p.parse_args()
    r=Runner(a.root,Path(__file__).resolve().parents[1]);controls=Controls(r,a.allow_restart)
    for identity in a.cases.split(','):
        result=controls.run(identity);print(json.dumps({'case':identity,'status':result['status'],'checks':result.get('checks',{}),'error':result.get('error','')},ensure_ascii=True),flush=True)
