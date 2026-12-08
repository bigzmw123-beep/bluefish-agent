"""Scoped retrieval evaluation on a hash-frozen corpus, with saved failed cases."""
from pathlib import Path
import argparse,json,hashlib,sqlite3,time,statistics
from bluefish_agent.metrics import rate,timings
from bluefish_agent.retrieval import reciprocal_rank_fusion,recall_at_k,reciprocal_rank

def tokens(text):
    import re
    words=re.findall(r'[a-zA-Z0-9_]+|[\u4e00-\u9fff]',text.lower())
    return ' '.join(w for w in words if len(w)>1)+' '+' '.join(a+b for a,b in zip(words,words[1:]))

def run(dataset,cache_dir=None,minimum=None):
    path=Path(dataset);raw=path.read_bytes();digest=hashlib.sha256(raw).hexdigest()
    if digest!=path.with_suffix('.sha256').read_text().strip():raise ValueError('Golden dataset changed without a new version')
    data=json.loads(raw);docs=data['documents'];lookup={d['id']:d for d in docs}
    db=sqlite3.connect(':memory:');db.execute('CREATE VIRTUAL TABLE search USING fts5(id UNINDEXED,scope UNINDEXED,text)')
    for d in docs:db.execute('INSERT INTO search VALUES(?,?,?)',(d['id'],d['scope'],tokens(d['text'])))
    embedder=None;vectors={}
    if cache_dir:
        from fastembed import TextEmbedding
        import numpy as np
        embedder=TextEmbedding('BAAI/bge-small-zh-v1.5',cache_dir=cache_dir,threads=2)
        vectors=dict(zip(lookup,embedder.embed([d['text'] for d in docs])))
    records=[];candidate_scores=[]
    try:
        for case in data['questions']:
            scope=case['scope'];query=case['query'];candidates=[d for d in docs if d['scope']==scope]
            start=time.perf_counter();terms=list(dict.fromkeys(tokens(query).split()))[:60]
            match=' OR '.join('"'+t.replace('"','')+'"' for t in terms)
            lexical=[{'id':r[0]} for r in db.execute('SELECT id FROM search WHERE search MATCH ? AND scope=? ORDER BY bm25(search) LIMIT 30',(match,scope))] if match else []
            lex_ms=(time.perf_counter()-start)*1000;rankings={'lexical':lexical};latency={'lexical':lex_ms}
            if embedder:
                start=time.perf_counter();q=next(iter(embedder.embed([query])))
                scores=sorted([(float(q@vectors[d['id']]),d['id']) for d in candidates],reverse=True)
                vector=[{'id':i} for score,i in scores if score>=.42][:30]
                vec_ms=(time.perf_counter()-start)*1000;start=time.perf_counter()
                rankings.update(vector=vector,hybrid=reciprocal_rank_fusion(lexical,vector,limit=30))
                latency.update(vector=vec_ms,hybrid=lex_ms+vec_ms+(time.perf_counter()-start)*1000)
                score_lookup={ident:score for score,ident in scores}
                candidate_scores.append({'case':case['id'],'split':case['split'],'expected':case['expected'],'scores':score_lookup,'hybrid':[r['id'] for r in rankings['hybrid']]})
                if minimum is not None:
                    from bluefish_agent.relevance import screen
                    start=time.perf_counter()
                    rankings['hybrid_gated']=screen([dict(row,similarity=score_lookup[row['id']]) for row in rankings['hybrid']],minimum)
                    latency['hybrid_gated']=latency['hybrid']+(time.perf_counter()-start)*1000
            for method,ranking in rankings.items():
                actual=[r['id'] for r in ranking[:5]]
                chars=sum(len(lookup[i]['text']) for i in actual)
                records.append({'case':case['id'],'query':query,'split':case['split'],'category':case['category'],'method':method,'expected':case['expected'],'actual':actual,
                    'recall_at_5':recall_at_k(case['expected'],actual,5) if case['expected'] else None,
                    'mrr':reciprocal_rank(case['expected'],actual) if case['expected'] else None,
                    'abstained':not actual,'cross_scope_leak':any(lookup[i]['scope']!=scope for i in actual),
                    'passed':bool(set(case['expected'])&set(actual)) if case['expected'] else not actual,
                    'latency_ms':latency[method],'retrieved_context_chars':chars,'full_context_chars':sum(len(d['text']) for d in candidates)})
    finally:db.close()
    summary={}
    for split in ('dev','test'):
        for method in rankings:
            rows=[r for r in records if r['split']==split and r['method']==method];answered=[r for r in rows if r['expected']];empty=[r for r in rows if not r['expected']]
            summary[split+'/'+method]={'questions':len(rows),'answerable_hit_at_5':rate(sum(r['recall_at_5'] for r in answered),len(answered)),
                'mrr':statistics.mean(r['mrr'] for r in answered) if answered else None,
                'no_answer_correct_abstention':rate(sum(r['abstained'] for r in empty),len(empty)),
                'cross_scope_leaks':sum(r['cross_scope_leak'] for r in rows),'latency':timings([r['latency_ms'] for r in rows]),
                'mean_retrieved_context_chars':statistics.mean(r['retrieved_context_chars'] for r in rows),
                'context_char_reduction_vs_all_docs':1-sum(r['retrieved_context_chars'] for r in rows)/sum(r['full_context_chars'] for r in rows)}
    return {'dataset_sha256':digest,'synthetic':True,'documents':len(docs),'questions':len(data['questions']),'embedding':'BAAI/bge-small-zh-v1.5' if embedder else None,
        'threshold':.42,'llm_calls':0,'usage_tokens':None,'limitations':['Synthetic template families, not independent user traffic.','Character count is not token usage.','Warm model latency, sequential samples.','Confidence intervals assume independent trials; correlated templates weaken that assumption.'],
        'minimum_similarity':minimum,'candidate_scores':candidate_scores,'summary':summary,'failures':[r for r in records if not r['passed']],'cases':records}

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--dataset',default=str(Path(__file__).with_name('memory-v1.json')));parser.add_argument('--cache-dir');parser.add_argument('--minimum',type=float);parser.add_argument('--output',default='artifacts/memory-benchmark.json');args=parser.parse_args()
    report=run(args.dataset,args.cache_dir,args.minimum);path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8');print(json.dumps(report['summary'],ensure_ascii=False,indent=2))
    if any(r['cross_scope_leak'] for r in report['cases']):raise SystemExit('Scope isolation violated')
