"""Real subprocess exits, timeout, leases and partial resume; synthetic effects only."""
import argparse,asyncio,json,os,sqlite3,subprocess,sys,tempfile,time
from pathlib import Path
from contextlib import closing
from bluefish_agent.tasks import Engine,Step,TaskBusy,UncertainWrite
from bluefish_agent.metrics import rate,timings

def worker(directory,kind):
    root=Path(directory)
    async def read(ctx):
        if kind=='crash_read':os._exit(37)
        return 'read'
    async def write(ctx):
        (root/'effect.txt').write_text('effect\n');os._exit(37)
    e=Engine(root/'tasks.sqlite3',[Step('read'),Step('write',True)],{'read':read,'write':write});asyncio.run(e.run('task'))

async def run():
    rows=[]
    with tempfile.TemporaryDirectory() as directory:
        for family in ('transient_read','read_timeout','write_timeout','cancel_during_read','concurrent_runner','idempotent_replay','partial_resume','plan_change','crash_read','crash_write'):
            for n in range(10):
                root=Path(directory)/f'{family}-{n}';root.mkdir();counts={'read':0,'write':0};entered=asyncio.Event();release=asyncio.Event()
                async def read(ctx):
                    counts['read']+=1
                    if family=='transient_read' and counts['read']==1:raise ConnectionError('injected')
                    if family=='read_timeout':await asyncio.sleep(.02)
                    if family in ('cancel_during_read','concurrent_runner'):entered.set();await release.wait()
                    return 'read'
                async def write(ctx):
                    counts['write']+=1
                    if family=='write_timeout':await asyncio.sleep(.02)
                    return 'written'
                steps=[Step('read',timeout=.005 if family=='read_timeout' else 30),Step('write',True,timeout=.005 if family=='write_timeout' else 30)]
                e=Engine(root/'tasks.sqlite3',steps,{'read':read,'write':write});identity=e.create({},'task');start=time.perf_counter();passed=False;error=None
                try:
                    if family in ('crash_read','crash_write'):
                        child=await asyncio.to_thread(subprocess.run,[sys.executable,'-B',__file__,'--worker',str(root),'--kind',family],capture_output=True,timeout=20)
                        if child.returncode!=37:raise RuntimeError('Worker did not exit at injected point')
                        with closing(sqlite3.connect(e.path)) as db,db:db.execute('UPDATE tasks SET lease_until=0')
                        if family=='crash_write':
                            try:await e.run(identity)
                            except UncertainWrite:passed=counts['write']==0 and (root/'effect.txt').read_text().splitlines()==['effect']
                        else:await e.run(identity);passed=counts=={'read':1,'write':1}
                    elif family in ('cancel_during_read','concurrent_runner'):
                        runner=asyncio.create_task(e.run(identity));await entered.wait()
                        if family=='cancel_during_read':
                            runner.cancel()
                            try:await runner
                            except asyncio.CancelledError:passed=counts['write']==0
                        else:
                            try:await e.run(identity)
                            except TaskBusy:passed=True
                            release.set();await runner;passed=passed and counts['write']==1
                    elif family=='plan_change':
                        changed=Engine(e.path,[Step('different')],{'different':read})
                        try:await changed.run(identity)
                        except ValueError:passed=counts['read']==0 and counts['write']==0
                    elif family=='partial_resume':
                        # A checkpointed read and expired worker lease; no process kill in this family.
                        e._step(identity,0,'done','read');e=Engine(e.path,steps,{'read':read,'write':write});await e.run(identity);passed=counts=={'read':0,'write':1}
                    else:
                        try:await e.run(identity)
                        except TimeoutError:passed=family=='read_timeout' and counts=={'read':2,'write':0}
                        except UncertainWrite:
                            try:await e.run(identity)
                            except UncertainWrite:passed=family=='write_timeout' and counts['write']==1
                        else:
                            if family=='idempotent_replay':await e.run(identity)
                            passed=counts=={'read':2 if family=='transient_read' else 1,'write':1}
                except Exception as exc:error=type(exc).__name__
                rows.append({'family':family,'repeat':n,'passed':passed,'error_type':error,'handler_counts':dict(counts),'latency_ms':(time.perf_counter()-start)*1000})
    return {'synthetic':True,'cases':rows,'real_account_writes':0,'model_calls':0,'limitations':['Ten correlated repetitions per family.','Lease expiry after subprocess exit is explicitly simulated, not a wall-clock wait.','Correct stopping is not successful task completion.'],'summary':{'cases':len(rows),'correct_handling':rate(sum(r['passed'] for r in rows),len(rows)),'actual_subprocess_exit_cases':sum(r['family'] in ('crash_read','crash_write') for r in rows),'latency':timings([r['latency_ms'] for r in rows])},'failures':[r for r in rows if not r['passed']]}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--worker');p.add_argument('--kind');p.add_argument('--output',default='artifacts/resilience-v2.json');args=p.parse_args()
    if args.worker:worker(args.worker,args.kind)
    else:
        report=asyncio.run(run());path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,indent=2),'utf-8');print(json.dumps(report['summary']))
        if report['failures']:raise SystemExit(1)
