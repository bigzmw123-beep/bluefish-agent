"""Run hidden checks after an operator has inspected one AST-blocked artifact.

This is an explicit review step, never an automatic retry of DSH execution.
Original row stays immutable; the separate review receipt includes artifact hash.
"""
import argparse,hashlib,json,subprocess,sys
from pathlib import Path

def review(a):
    out=Path(a.output);rows=json.loads((out/'ledger.json').read_text('utf-8'));record=rows[a.case];folder=Path(a.workspace)/record['job']/'outputs';app=folder/'app.py';raw=app.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=a.sha256:raise ValueError('Artifact differs from reviewed code')
    data=json.loads(Path(a.dataset).read_text('utf-8'));case=next(c for c in data['cases'] if c['id']==a.case.split('-')[0]);function={'D01':'convert','D02':'shipping','D03':'normalize'}[case['id']]
    script='import runpy,json,sys\nf=runpy.run_path(sys.argv[1])[sys.argv[2]]\nr=[]\nfor c in json.loads(sys.argv[3]):\n try:\n  v=f(c["input"]);r.append("error" not in c and v==c.get("expected"))\n except Exception as e:r.append(type(e).__name__==c.get("error"))\nprint(json.dumps(r))\n'
    result=subprocess.run([sys.executable,'-I','-S','-c',script,str(app),function,json.dumps(case['checks'])],capture_output=True,text=True,timeout=15)
    checks=json.loads(result.stdout) if result.returncode==0 else []
    value={'case':a.case,'artifact_sha256':a.sha256,'review':'operator inspected generated source and explicitly permitted independent execution','checks':checks,'business_passed':len(checks)==len(case['checks']) and all(checks),'original_result_retained':True}
    (out/(a.case+'-review.json')).write_text(json.dumps(value,indent=2)+'\n','utf-8');print(json.dumps(value))

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--case',required=True);p.add_argument('--sha256',required=True);p.add_argument('--workspace',required=True);p.add_argument('--output',default='artifacts/delivery-ablation-v1-rerun');p.add_argument('--dataset',default='benchmarks/delivery-ablation-v1.json');review(p.parse_args())
