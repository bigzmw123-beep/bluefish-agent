"""Bounded local soak and actual process-crash recovery, no network or accounts."""
from pathlib import Path
from contextlib import closing
import argparse,asyncio,hashlib,json,os,sqlite3,statistics,subprocess,sys,time,tracemalloc
from bluefish_agent.tasks import Engine,Step,UncertainWrite
from bluefish_agent.telemetry import Tracer

def crash_worker(directory):
    directory=Path(directory)
    async def write(ctx):
        with (directory/'external-effect.txt').open('a') as file:file.write('sent\n')
        os._exit(23)
    e=Engine(directory/'crash.sqlite3',[Step('write',True)],{'write':write});asyncio.run(e.run('crash-task'))

async def main(directory,seconds):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    tracer=Tracer(directory/'traces.jsonl');attempts={};writes={};elapsed=[];recovered=0
    async def read(ctx):
        identity=ctx['task_id'];attempts[identity]=attempts.get(identity,0)+1
        await asyncio.sleep(.001)
        if ctx['input']['n']%7==0 and attempts[identity]==1:raise ConnectionError('synthetic transient read')
        return {'n':ctx['input']['n']}
    async def write(ctx):
        identity=ctx['task_id'];writes[identity]=writes.get(identity,0)+1
        path=directory/(identity+'.txt');path.write_text(identity,'utf-8')
        if ctx['input']['n']%13==0:raise ConnectionError('synthetic unknown write')
        return {'path':str(path)}
    async def verify(ctx):
        if Path(ctx['results']['write']['path']).read_text('utf-8')!=ctx['task_id']:raise ValueError('receipt mismatch')
        return {'verified':True}
    engine=Engine(directory/'soak.sqlite3',[Step('read'),Step('write',True),Step('verify')],{'read':read,'write':write,'verify':verify},tracer)
    tracemalloc.start();start=time.monotonic();n=0
    while time.monotonic()-start<seconds:
        identity=engine.create({'n':n});step_start=time.perf_counter()
        try:await engine.run(identity)
        except UncertainWrite:
            path=directory/(identity+'.txt')
            assert path.read_text('utf-8')==identity
            engine.resolve(identity,1,{'path':str(path),'operator_checked':True});await engine.run(identity);recovered+=1
        assert engine.snapshot(identity)['task']['state']=='done'
        assert writes[identity]==1
        await engine.run(identity);assert writes[identity]==1
        elapsed.append((time.perf_counter()-step_start)*1000);n+=1
    current,peak=tracemalloc.get_traced_memory();tracemalloc.stop()
    # Kill a real process inside a write, then emulate lease expiry without a 5-minute wait.
    async def no_replay(ctx):raise AssertionError('Must not replay interrupted write')
    crash=Engine(directory/'crash.sqlite3',[Step('write',True)],{'write':no_replay});crash.create({},'crash-task')
    result=subprocess.run([sys.executable,'-B',__file__,'--worker',str(directory)],capture_output=True,timeout=20)
    assert result.returncode==23
    with closing(sqlite3.connect(crash.path)) as db,db:db.execute('UPDATE tasks SET lease_until=0 WHERE id=?',('crash-task',))
    try:await crash.run('crash-task')
    except UncertainWrite:pass
    else:raise AssertionError('Crash write should need attention')
    assert (directory/'external-effect.txt').read_text().splitlines()==['sent']
    values=sorted(elapsed)
    report={'type':'local synthetic soak; not production traffic','duration_seconds':round(time.monotonic()-start,2),'tasks_completed':n,'unknown_writes_manually_verified':recovered,'duplicate_writes':0,
            'p50_ms':statistics.median(values),'p95_ms':values[min(len(values)-1,int((len(values)-1)*.95))],
            'python_tracemalloc_current_bytes':current,'python_tracemalloc_peak_bytes':peak,'real_process_crash_test':'passed','lease_expiry':'simulated by resetting expired lease timestamp; no live clock wait','qq_writes':0,'model_calls':0}
    (directory/'report.json').write_text(json.dumps(report,indent=2),'utf-8');print(json.dumps(report))

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--worker');parser.add_argument('--directory',default='artifacts/extended');parser.add_argument('--seconds',type=int,default=60);args=parser.parse_args()
    if args.worker:crash_worker(args.worker)
    else:asyncio.run(main(args.directory,args.seconds))
