"""Only the dev split can select a screening threshold; test labels are ignored."""
import argparse,json
from pathlib import Path

def calibrate(report):
    dev=[r for r in report['candidate_scores'] if r['split']=='dev']
    if not dev or not any(not r['expected'] for r in dev):raise ValueError('Dev requires positives and negatives')
    trials=[]
    for cutoff in [round(.42+i*.01,2) for i in range(44)]:
        positive=[r for r in dev if r['expected']];negative=[r for r in dev if not r['expected']]
        def chosen(r):return [ident for ident in r['hybrid'] if r['scores'][ident]>=cutoff][:5]
        recall=sum(bool(set(r['expected'])&set(chosen(r))) for r in positive)/len(positive)
        abstention=sum(not chosen(r) for r in negative)/len(negative)
        trials.append({'minimum':cutoff,'dev_hit_at_5':recall,'dev_abstention':abstention,'balanced_score':(recall+abstention)/2})
    eligible=[r for r in trials if r['dev_hit_at_5']>=.95]
    if not eligible:raise ValueError('No threshold meets the predeclared 95% dev recall floor')
    best=max(eligible,key=lambda r:(r['dev_abstention'],r['dev_hit_at_5'],-r['minimum']))
    return {'dataset_sha256':report['dataset_sha256'],'selected_on':'dev only','objective':'maximize dev abstention subject to Hit@5 >= .95; ties favor recall then lower threshold','dev_questions':len(dev),'selected':best,'trials':trials}

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('report');parser.add_argument('--output',default='artifacts/relevance-policy.json');args=parser.parse_args()
    result=calibrate(json.loads(Path(args.report).read_text('utf-8')));path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(result,indent=2));print(json.dumps(result['selected']))
