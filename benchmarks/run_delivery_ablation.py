"""Real DSH transport ablation in separate benchmark-owned sessions; no QQ writes."""
import argparse,asyncio,hashlib,json,subprocess,sys,time
from pathlib import Path
from bluefish_agent.assistant import JobStore
from bluefish_agent.shared_sessions import Conversations,DesktopChannel,SharedWorker
from bluefish_agent.execution_protocol import ExecutionRequest
from bluefish_agent.execution_context import assemble
from bluefish_agent.computer_workflows import CONTRACTS,Workflows

async def run(args):
    dataset=Path(args.dataset);raw=dataset.read_bytes();digest=hashlib.sha256(raw).hexdigest()
    if digest!=dataset.with_suffix('.sha256').read_text().strip():raise ValueError('Dataset changed')
    cases=json.loads(raw)['cases'];out=Path(args.output).resolve();out.mkdir(parents=True,exist_ok=True)
    protocol={'sha256':digest,'modes':['direct','workflow','workflow_memory'],'repeats':1,'transport':'installed DSH Desktop; fresh session per arm/case','usage':'DSH does not expose billing token totals through this adapter; not estimated'}
    pp=out/'protocol.json'
    if pp.exists() and json.loads(pp.read_text('utf-8'))!=protocol:raise ValueError('Protocol changed')
    pp.write_text(json.dumps(protocol,indent=2),'utf-8')
    work=Path(args.workspace).resolve();store=JobStore(out/'state');convs=Conversations(store,work);settings=json.loads((Path(args.root)/'app/integrations/dsh-channel.json').read_text('utf-8'));worker=SharedWorker(store,DesktopChannel(settings),convs,timeout=480)
    ledger=out/'ledger.json';records=json.loads(ledger.read_text('utf-8')) if ledger.exists() else {};rows=[]
    for i,case in enumerate(cases):
      for offset in range(3):
        mode=protocol['modes'][(i+offset)%3];key=case['id']+'-'+mode;dest=out/(key+'.json')
        if dest.exists():rows.append(json.loads(dest.read_text('utf-8')));continue
        if key in records:raise RuntimeError('Previous request unresolved; inspect DSH session rather than replay '+key)
        conv=convs.new('benchmark',title='Ablation '+key);job=store.create('benchmark',key,case['task'],conversation_id=conv['id']);job=store.claim();records[key]={'job':job['id'],'conversation':conv['id'],'state':'sending'};ledger.write_text(json.dumps(records,indent=2),'utf-8')
        workflow=CONTRACTS['implementation']['instructions'] if mode!='direct' else ''
        memory=case['memory'] if mode=='workflow_memory' else ''
        packet=assemble(case['task'],memory,'','outputs/'+job['id'],[],workflow)
        req=ExecutionRequest(packet['text']);start=time.perf_counter();await worker.run_job(job,execution=req);result=req.result
        if result is None:raise RuntimeError('Missing executor result')
        store.finish(job['id'],result.state,result.summary,error=result.error,artifacts=result.artifacts)
        folder=work/job['id']/'outputs';app=folder/'app.py';business=[];review='no code'
        if app.exists():
            # Inspect AST before executing tiny generated functions, not arbitrary agent tools.
            import ast
            tree=ast.parse(app.read_text('utf-8-sig'));blocked=(ast.Import,ast.ImportFrom,ast.With,ast.AsyncWith)
            # String.strip is permitted; all other attributes require manual review.
            unsafe=any(isinstance(n,blocked) or isinstance(n,ast.Call) and (isinstance(n.func,ast.Attribute) and n.func.attr!='strip' or isinstance(n.func,ast.Name) and n.func.id in ('exec','eval','open','compile','__import__','getattr','setattr','globals','locals','input')) for n in ast.walk(tree))
            review='manual review required' if unsafe else 'bounded AST review passed'
            if not unsafe:
                function={'D01':'convert','D02':'shipping','D03':'normalize'}[case['id']]
                script='import runpy,json,sys\nf=runpy.run_path(sys.argv[1])[sys.argv[2]]\nr=[]\nfor c in json.loads(sys.argv[3]):\n try:\n  v=f(c["input"]);r.append("error" not in c and v==c.get("expected"))\n except Exception as e:r.append(type(e).__name__==c.get("error"))\nprint(json.dumps(r))\n'
                completed=subprocess.run([sys.executable,'-I','-S','-c',script,str(app),function,json.dumps(case['checks'])],capture_output=True,text=True,timeout=15)
                if completed.returncode==0:business=json.loads(completed.stdout)
        checks=Workflows(store).evaluate({'kind':'implementation','data':{'contract':CONTRACTS['implementation']}},folder)
        row={'case':case['id'],'mode':mode,'state':result.state,'summary':result.summary,'error':result.error,'input_characters':packet['characters'],'elapsed_ms':round((time.perf_counter()-start)*1000,2),'independent_checks':business,'business_passed':len(business)==len(case['checks']) and all(business),'contract_passed':bool(checks) and all(c['passed'] for c in checks),'contract_checks':checks,'code_review':review,'artifacts':[{'name':a['name'],'sha256':a['sha256']} for a in result.artifacts],'token_usage':None}
        dest.write_text(json.dumps(row,ensure_ascii=False,indent=2),'utf-8');rows.append(row);records[key]['state']='recorded';ledger.write_text(json.dumps(records,indent=2),'utf-8');print(json.dumps({'finished':len(rows),'total':9,'case':key,'state':result.state,'business_passed':row['business_passed']}),flush=True)
    report={'protocol':protocol,'real_dsh':True,'native_qq':False,'cases':rows,'summary':{m:{'n':3,'business_passed':sum(r['business_passed'] for r in rows if r['mode']==m),'contract_passed':sum(r['contract_passed'] for r in rows if r['mode']==m),'input_characters':sum(r['input_characters'] for r in rows if r['mode']==m)} for m in protocol['modes']},'limitations':['Three small synthetic Python tasks; not production success rates.','Memory arm receives prior requirements intentionally unavailable to other arms.','Safe clarification is not successful implementation; inspect summaries separately.','Model/runtime nondeterminism and execution order remain confounders.','AST review is a narrow review aid, not an OS security sandbox.','Raw billing tokens unavailable; characters are not tokens.']}
    (out/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n','utf-8');print(json.dumps(report['summary']),flush=True)

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',required=True);p.add_argument('--workspace',required=True,help='Benchmark-owned subdirectory within registered DSH task root');p.add_argument('--dataset',default='benchmarks/delivery-ablation-v1.json');p.add_argument('--output',default='artifacts/delivery-ablation-v1');asyncio.run(run(p.parse_args()))
