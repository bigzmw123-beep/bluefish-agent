"""Deterministic retrieval-component baseline, not an LLM or production benchmark."""
from pathlib import Path
import argparse,json,time,statistics
from .retrieval import reciprocal_rank_fusion,recall_at_k,reciprocal_rank

CASES=[
 {'id':'overlap','expected':['a'],'lexical':['b','a'],'vector':['a','c']},
 {'id':'lexical_only','expected':['unique'],'lexical':['unique'],'vector':['b','c']},
 {'id':'semantic_only','expected':['paraphrase'],'lexical':[],'vector':['paraphrase','c']},
 {'id':'no_answer','expected':[],'lexical':[],'vector':[]},
 {'id':'multi_evidence','expected':['a','b'],'lexical':['a','b'],'vector':['b','a']},
]
def evaluate():
    report={'scope':'synthetic pre-ranked candidates; validates fusion only','actual_llm_requests':0,'methods':{}}
    for method in ('lexical','vector','hybrid'):
        rows=[]
        for case in CASES:
            start=time.perf_counter()
            rankings=[[{'id':i} for i in case[name]] for name in ('lexical','vector')]
            ids=[r['id'] for r in reciprocal_rank_fusion(*rankings)] if method=='hybrid' else case[method]
            rows.append({'case':case['id'],'recall_at_3':recall_at_k(case['expected'],ids,3),'mrr':reciprocal_rank(case['expected'],ids),'duration_ms':(time.perf_counter()-start)*1000})
        report['methods'][method]={'mean_recall_at_3':statistics.mean(r['recall_at_3'] for r in rows),'cases':rows}
    return report
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output',default='artifacts/component-baseline.json');args=parser.parse_args()
    report=evaluate();path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8');print(json.dumps(report,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
