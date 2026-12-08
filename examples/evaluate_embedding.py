"""Real local embedding, synthetic game records. Never loads a user's chat DB."""
from pathlib import Path
from contextlib import closing
import argparse,json,os,sqlite3,tempfile,time,statistics
from bluefish_agent.adapters.legacy_memory import Rag,terms
from bluefish_agent.retrieval import reciprocal_rank_fusion,recall_at_k,reciprocal_rank

DOCS=[('bluff','owner','holdem','第三手管理员诈唬加注，肥鱼以为对方有强牌，选择弃牌。'),
      ('guess','owner','number_guess','第四轮管理员猜测1234得到1A2B，肥鱼随后猜中答案，赢得这一局。'),
      ('river','owner','holdem','河牌出现红桃，肥鱼凑成同花，管理员用两对跟注，最终肥鱼获胜。'),
      ('private','other','holdem','管理员诈唬加注以后，另一位用户的独立牌局记录不能被owner看到。')]
QUERIES=[('我虚张声势把你吓退的那一手','bluff'),('第三手你为什么弃牌','bluff'),('管理员诈唬加注','bluff'),
         ('猜1234反馈是什么','guess'),('第四轮几A几B','guess'),('猜数字最后谁获胜','guess'),
         ('最后一张牌出来你凑到了什么','river'),('红桃同花那局谁赢了','river'),('河牌跟注结果','river')]

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--cache-dir');parser.add_argument('--output',default='artifacts/embedding-baseline.json');args=parser.parse_args()
    if args.cache_dir:os.environ['BLUEFISH_EMBEDDING_CACHE']=str(Path(args.cache_dir).resolve())
    with tempfile.TemporaryDirectory() as directory:
        base=Path(directory);source=base/'local.bluefish-games';source.mkdir()
        with closing(sqlite3.connect(source/'games.sqlite3')) as db,db:
            db.execute('CREATE TABLE sessions(id,scope,game,started,status,stats,summary,feeling)')
            for sid,scope,game,text in DOCS:db.execute('INSERT INTO sessions VALUES(?,?,?,?,?,?,?,?)',(sid,scope,game,1796000000,'ended','{}',text,''))
        rag=Rag(base);rag.sync();results=[]
        for query,expected in QUERIES:
            started=time.perf_counter();vec=rag.embed([query])[0]
            import sqlite_vec
            with rag.db() as db:
                db.enable_load_extension(True);sqlite_vec.load(db);db.enable_load_extension(False)
                vector=[dict(r) for r in db.execute('SELECT id,session,1-vec_distance_cosine(embedding,?) AS similarity FROM chunks WHERE scope=? ORDER BY similarity DESC LIMIT 30',(vec,'owner')) if r['similarity']>=.42]
                match=' OR '.join('"'+v+'"' for v in terms(query).split()[:60])
                ids=[r[0] for r in db.execute('SELECT id FROM lexical WHERE lexical MATCH ? AND scope=? ORDER BY bm25(lexical) LIMIT 30',(match,'owner'))]
                lookup={r['id']:dict(r) for r in db.execute('SELECT id,session FROM chunks WHERE scope=?',('owner',))}
                lexical=[lookup[i] for i in ids if i in lookup]
            rankings={'lexical':lexical,'vector':vector,'hybrid':reciprocal_rank_fusion(lexical,vector,limit=30)}
            for method,ranking in rankings.items():
                # Score document IDs after chunk deduplication, not repeated chunks.
                actual=list(dict.fromkeys(r['session'] for r in ranking))
                results.append({'query':query,'expected':expected,'method':method,'recall_at_3':recall_at_k([expected],actual,3),'mrr':reciprocal_rank([expected],actual),'returned_sessions':actual[:3]})
            results[-1]['pipeline_elapsed_ms']=(time.perf_counter()-started)*1000
        # Scope isolation is a mandatory assertion, separate from ranking quality.
        assert not any('private' in r['returned_sessions'] for r in results)
        report={'dataset':'9 synthetic labeled questions, 4 synthetic sessions including another user','embedding':'BAAI/bge-small-zh-v1.5 (real local ONNX)','llm_calls':0,'limitations':'Small fixture, not production traffic; no claim of a general accuracy gain. First model startup excluded from per-query elapsed times.',
                'summary':{method:{'recall_at_3':statistics.mean(r['recall_at_3'] for r in results if r['method']==method),'mrr':statistics.mean(r['mrr'] for r in results if r['method']==method)} for method in rankings},'cases':results}
        path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8');print(json.dumps(report['summary'],ensure_ascii=False))
if __name__=='__main__':main()
