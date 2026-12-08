"""Replay the frozen suite through production task_intake.resolve; routing excluded."""
import argparse,asyncio,json,tempfile,time
from pathlib import Path
from run_intake import load
from run_agent import credentials,request
from bluefish_agent.assistant import JobStore
from bluefish_agent.task_intake import resolve

async def run(a):
    data,digest=load(a.dataset);base,key,model=credentials(a.local_config);out=Path(a.output);out.mkdir(parents=True,exist_ok=True);rows=[];sem=asyncio.Semaphore(3)
    async def one(case):
        dest=out/(case['id']+'.json')
        if dest.exists():rows.append(json.loads(dest.read_text('utf-8')));return
        async with sem:
          with tempfile.TemporaryDirectory(prefix='bluefish-intake-') as directory:
            store=JobStore(Path(directory));ids={};reverse={}
            for h in data['history']:
                owner='other-owner' if h['project']=='foreign' else 'benchmark'
                j=store.create(owner,h['id'],h['task'],project_id=h['project']);store.claim();store.finish(j['id'],'completed',h['facts'],artifacts=[{'name':f,'relative_path':'outputs/'+f,'sha256':'fixture','bytes':1} for f in h['files']]);ids[h['id']]=j['id'];reverse[j['id']]=h['id']
            calls=0;usage={};error='';value=None;start=time.perf_counter()
            async def generate(messages):
                nonlocal calls
                calls+=1;raw,u=await asyncio.to_thread(request,base,key,model,messages,True)
                for k in ('prompt_tokens','completion_tokens'):usage[k]=usage.get(k,0)+u.get(k,0)
                return raw
            try:value=await resolve(store,'benchmark',case['project'],case['text'],generate)
            except Exception as exc:error=type(exc).__name__
            expected=case['expected'];actual_parent=reverse.get(value['parent_id'],'') if value else ''
            expected_question=expected['action']=='clarify'
            passed=value is not None and actual_parent==expected['parent'] and bool(value['question'])==expected_question
            row={'case':case['id'],'category':case['category'],'expected_parent':expected['parent'],'actual_parent':actual_parent,'expected_question':expected_question,'question':value['question'] if value else '', 'passed':passed,'error_type':error,'model_calls':calls,'usage':usage,'elapsed_ms':round((time.perf_counter()-start)*1000,2),'scope_leak':bool(actual_parent and next(h for h in data['history'] if h['id']==actual_parent)['project']!=case['project'])}
            dest.write_text(json.dumps(row,ensure_ascii=False,indent=2),'utf-8');rows.append(row)
    await asyncio.gather(*(one(c) for c in data['cases'] if c['expected']['action']!='reply'))
    report={'dataset_sha256':digest,'model':model,'module':'bluefish_agent.task_intake.resolve','n':len(rows),'passed':sum(r['passed'] for r in rows),'scope_leaks':sum(r['scope_leak'] for r in rows),'limitations':['Synthetic JobStore fixtures; no QQ network messages.','Reply cases excluded: dialogue routing occurs before this resolver.','Measures parent resolution and clarification, not workflow selection.','First run kept without tuning against results.'],'cases':sorted(rows,key=lambda r:r['case'])}
    (out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n','utf-8');print(json.dumps({k:v for k,v in report.items() if k!='cases'}),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--dataset',default='benchmarks/intake-v1.json');p.add_argument('--local-config');p.add_argument('--output',default='artifacts/intake-production-v1');asyncio.run(run(p.parse_args()))
