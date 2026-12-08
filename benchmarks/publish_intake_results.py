"""Copy synthetic, credential-free reports into versioned evidence."""
import json,sqlite3
from pathlib import Path

def publish():
    pairs=[('artifacts/intake-v1/report.json','docs/validation/intake-ablation-v1.json'),('artifacts/intake-production-v1/report.json','docs/validation/intake-production-v1.json'),('artifacts/delivery-ablation-v1-rerun/report.json','docs/validation/delivery-ablation-v1.json')]
    for source,target in pairs:
        value=json.loads(Path(source).read_text('utf-8'))
        if 'delivery-' in source:
            # Original environment failure stays visible, not silently replaced by rerun.
            initial=json.loads(Path('artifacts/delivery-ablation-v1/report.json').read_text('utf-8'))
            value['initial_environment_failure']={'attempts':len(initial['cases']),'reason':'workspace outside registered task root; rejected before execution','all_interrupted':all(r['state']=='interrupted' for r in initial['cases']),'rerun_policy':'new benchmark-owned directory under authorized task root; initial records preserved'}
            reviews=[json.loads(p.read_text('utf-8')) for p in Path(source).parent.glob('*-review.json')]
            ledger=json.loads((Path(source).parent/'ledger.json').read_text('utf-8'))
            with sqlite3.connect(Path(source).parent/'state/jobs.sqlite3') as db:
                for row in value['cases']:
                    job=ledger[row['case']+'-'+row['mode']]['job']
                    metric=db.execute('SELECT tool_calls FROM task_metrics WHERE job=?',(job,)).fetchone()
                    row['tool_calls']=metric[0] if metric else None
            value['operator_reviews']=reviews
            value['reviewed_summary']={}
            for mode in value['protocol']['modes']:
                group=[r for r in value['cases'] if r['mode']==mode];passed=0
                for row in group:
                    review=next((v for v in reviews if v['case']==row['case']+'-'+mode),None)
                    if review:
                        artifact=next(a for a in row['artifacts'] if a['name']=='app.py')
                        if artifact['sha256']!=review['artifact_sha256']:raise ValueError('Review hash mismatch')
                    passed+=bool(review['business_passed'] if review else row['business_passed'])
                value['reviewed_summary'][mode]={'n':len(group),'business_passed':passed,'contract_passed':sum(r['contract_passed'] for r in group),'elapsed_ms':[r['elapsed_ms'] for r in group],'tool_calls':sum(r['tool_calls'] or 0 for r in group)}
            value['limitations'].append('Fresh model sessions share the registered benchmark filesystem tree; this is not OS-level isolation and does not establish causal memory benefit.')
            value['limitations'].append('DSH uses the installed runtime configuration; exact model version and sampling parameters were not independently pinned by this harness.')
        Path(target).write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n','utf-8')
    print('Published three synthetic reports without credential configuration or session identifiers')

if __name__=='__main__':publish()
