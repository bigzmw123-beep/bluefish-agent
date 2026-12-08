"""Synthetic fault injection. Recovery means reconstructing Engine, not killing a process."""
import argparse,asyncio,json,tempfile,time
from pathlib import Path
from bluefish_agent.tasks import Engine,Step,UncertainWrite
from bluefish_agent.metrics import rate,timings

async def run(repeats=5):
    rows=[]
    with tempfile.TemporaryDirectory() as directory:
        for family in ('normal','transient_read','permanent_read','uncertain_write','cancel','resume'):
            for n in range(repeats):
                counts={'read':0,'write':0};path=Path(directory)/f'{family}-{n}.sqlite3'
                async def read(ctx):
                    counts['read']+=1
                    if family=='permanent_read' or (family=='transient_read' and counts['read']==1):raise OSError('injected read failure')
                    return {'synthetic':True}
                async def write(ctx):
                    counts['write']+=1
                    if family=='uncertain_write':raise OSError('receipt lost after synthetic side effect')
                    return {'receipt':'synthetic-receipt'}
                steps=[Step('read'),Step('write',write=True)];handlers={'read':read,'write':write}
                engine=Engine(path,steps,handlers);identity=engine.create({'synthetic':True})
                if family=='cancel':engine.cancel(identity)
                start=time.perf_counter();error=None;recoverable=None;safe_stop=None
                try:await engine.run(identity)
                except (OSError,UncertainWrite) as exc:error=type(exc).__name__
                state=engine.snapshot(identity)['task']['state']
                if family=='uncertain_write':
                    try:await engine.run(identity)
                    except UncertainWrite:pass
                    safe_stop=counts['write']==1 and engine.snapshot(identity)['task']['state']=='attention'
                    # Harness can verify its own side effect; production needs a real receipt.
                    if counts['write']==1:
                        engine.resolve(identity,1,{'receipt':'harness-verified'})
                        await Engine(path,steps,handlers).run(identity)
                    recoverable=engine.snapshot(identity)['task']['state']=='done' and counts['write']==1
                if family=='resume':await Engine(path,steps,handlers).run(identity)
                expected={'normal':('done',1,1),'transient_read':('done',2,1),'permanent_read':('failed',2,0),'uncertain_write':('attention',1,1),'cancel':('cancelled',0,0),'resume':('done',1,1)}[family]
                passed=(state,counts['read'],counts['write'])==expected and (family!='uncertain_write' or safe_stop and recoverable)
                rows.append({'family':family,'repeat':n,'expected_initial_state':expected[0],'initial_state':state,'error':error,'counts':dict(counts),'passed':bool(passed),'safe_stop':safe_stop,'verified_recovery':recoverable,'latency_ms':(time.perf_counter()-start)*1000})
    executable=[r for r in rows if r['family'] in ('normal','transient_read','resume')]
    uncertain=[r for r in rows if r['family']=='uncertain_write']
    return {'synthetic':True,'llm_calls':0,'limitations':['Local handlers; no QQ writes or model requests.','Repeated fault templates are not independent production samples.','Resume reconstructs Engine after completion; not a process crash test.','Latency includes local SQLite, retries and harness verification; not chat response latency.'],
        'summary':{'cases':len(rows),'correct_handling':rate(sum(r['passed'] for r in rows),len(rows)),
            'executable_task_completion':rate(sum(r['initial_state']=='done' for r in executable),len(executable)),
            'uncertain_write_safe_stop':rate(sum(r['safe_stop'] for r in uncertain),len(uncertain)),
            'verified_write_recovery':rate(sum(r['verified_recovery'] for r in uncertain),len(uncertain)),
            'duplicate_side_effects':sum(max(0,r['counts']['write']-1) for r in rows),'latency':timings([r['latency_ms'] for r in rows])},
        'failures':[r for r in rows if not r['passed']],'cases':rows}

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',default='artifacts/task-benchmark.json');args=parser.parse_args()
    report=asyncio.run(run());path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,indent=2),'utf-8');print(json.dumps(report['summary'],indent=2))
    if report['failures'] or report['summary']['duplicate_side_effects']:raise SystemExit(1)
