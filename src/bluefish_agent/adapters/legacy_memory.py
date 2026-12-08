"""Rebuildable local hybrid index. Original records remain authoritative."""
from pathlib import Path
from contextlib import contextmanager,closing
from datetime import datetime,timezone,timedelta
import hashlib,json,math,re,sqlite3,threading,time,os

MODEL='BAAI/bge-small-zh-v1.5'
CN=timezone(timedelta(hours=8))
LOCK=threading.RLock()
_models={}

def terms(text):
    words=re.findall(r'[a-z0-9_]+|[\u4e00-\u9fff]',text.lower())
    return ' '.join(words+[a+b for a,b in zip(words,words[1:])])

class Rag:
    def __init__(self,base):
        self.base=Path(base);self.root=self.base/'local.bluefish-memory/rag'
        self.root.mkdir(parents=True,exist_ok=True);self.path=self.root/'index.sqlite3'
        self.error=''
        from bluefish_agent.retrieval import VersionedCache
        self.cache=VersionedCache()
        with self.db() as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS chunks(id TEXT PRIMARY KEY,scope TEXT,domain TEXT,session TEXT,stamp REAL,path TEXT,text TEXT,hash TEXT,embedding BLOB);
            CREATE INDEX IF NOT EXISTS chunk_scope ON chunks(scope,domain,session);
            CREATE VIRTUAL TABLE IF NOT EXISTS lexical USING fts5(id UNINDEXED,scope UNINDEXED,tokens);
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT);
            CREATE TABLE IF NOT EXISTS routes(scope TEXT PRIMARY KEY,session TEXT,stamp REAL);
            CREATE TABLE IF NOT EXISTS queries(at REAL,scope TEXT,query TEXT,results TEXT,chars INTEGER);''')
    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path,timeout=20);db.row_factory=sqlite3.Row
        try:
            with db:yield db
        finally:db.close()
    def embed(self,texts):
        with LOCK:
            cache=os.environ.get('BLUEFISH_EMBEDDING_CACHE',str(self.root/'models'))
            key=cache
            if key not in _models:
                from fastembed import TextEmbedding
                _models[key]=TextEmbedding(model_name=MODEL,cache_dir=cache,threads=2)
            import numpy as np
            return [np.asarray(v,dtype='float32').tobytes() for v in _models[key].embed(texts)]
    def sync(self,rebuild=False):
        """Background-only, incremental; never called by the request hook."""
        source=self.base/'local.bluefish-games/games.sqlite3'
        if not source.exists():return 0
        with closing(sqlite3.connect(source.resolve().as_uri()+'?mode=ro',uri=True)) as db:
            db.row_factory=sqlite3.Row;rows=[dict(r) for r in db.execute('SELECT * FROM sessions')]
        valid={(r['scope'],r['id']) for r in rows}
        with self.db() as db:
            stale=[tuple(r) for r in db.execute('SELECT DISTINCT scope,session FROM chunks') if tuple(r) not in valid]
            for scope,sid in stale:
                paths=[r[0] for r in db.execute('SELECT DISTINCT path FROM chunks WHERE scope=? AND session=?',(scope,sid))]
                for r in db.execute('SELECT id FROM chunks WHERE scope=? AND session=?',(scope,sid)).fetchall():db.execute('DELETE FROM lexical WHERE id=?',(r[0],))
                db.execute('DELETE FROM chunks WHERE scope=? AND session=?',(scope,sid))
                db.execute('DELETE FROM metadata WHERE key=?',('doc:'+scope+':'+sid,))
                for relative in paths:
                    generated=(self.root/relative).resolve()
                    if generated.is_relative_to((self.root/'documents').resolve()) and generated.is_file():generated.unlink()
        detail=self.base/'local.bluefish-games/game-details.sqlite3';total=0
        for row in rows:
            if not re.fullmatch('[A-Za-z0-9_-]+',row['id']):continue
            game=row['game'];scope=row['scope'];sid=row['id']
            title='猜数字' if game=='number_guess' else '德州扑克' if game=='holdem' else game
            date=datetime.fromtimestamp(row['started'],CN).isoformat()
            sections=[f'# {title} · {date}\n场次：{sid}\n状态：{row["status"]}',
                '## 真实统计（程序记录）\n'+row['stats'],
                '## 场次摘要\n'+(row['summary'] or '游戏进行中，最终结果尚未确定。'),
                '## 肥鱼的角色感受（不是客观事实）\n'+(row.get('feeling') or '未记录')]
            if detail.exists():
                with closing(sqlite3.connect(detail.resolve().as_uri()+'?mode=ro',uri=True)) as db:
                    chats=db.execute('SELECT stamp,who,text FROM chat WHERE scope=? AND session=? ORDER BY stamp',(scope,sid)).fetchall()
                    events=db.execute('SELECT stamp,kind,body FROM events WHERE session=? ORDER BY stamp',(sid,)).fetchall()
                sections += ['## 游戏对话\n'+('肥鱼' if who=='fish' else '管理员')+'：'+text for _,who,text in chats]
                for _,kind,body in events:
                    data=json.loads(body);state=data.get('state',{})
                    for key in ('candidates','legal'):state.pop(key,None)
                    sections.append('## 关键过程 · '+kind+'\n'+json.dumps(data,ensure_ascii=False))
            owner=hashlib.sha256(scope.encode()).hexdigest()[:16]
            path=self.root/'documents/games'/owner/game/(sid+'.md');path.parent.mkdir(parents=True,exist_ok=True)
            content='\n\n'.join(sections);checksum=hashlib.sha256(content.encode()).hexdigest()
            with self.db() as db:old=db.execute('SELECT value FROM metadata WHERE key=?',('doc:'+scope+':'+sid,)).fetchone()
            if not rebuild and old and old[0]==checksum:continue
            # Section-sized chunks retain event boundaries and parent document link.
            chunks=[]
            for section in sections:
                for offset in range(0,len(section),700):
                    chunks.append(f'{title} {date} 场次{sid[:8]}\n'+section[offset:offset+850])
            embeddings=self.embed(chunks)
            tmp=path.with_suffix('.tmp');tmp.write_text(content,'utf-8');tmp.replace(path)
            with self.db() as db:
                ids=[r[0] for r in db.execute('SELECT id FROM chunks WHERE scope=? AND session=?',(scope,sid))]
                for ident in ids:db.execute('DELETE FROM lexical WHERE id=?',(ident,))
                db.execute('DELETE FROM chunks WHERE scope=? AND session=?',(scope,sid))
                for index,(text,vec) in enumerate(zip(chunks,embeddings)):
                    ident=hashlib.sha256((scope+sid+text).encode()).hexdigest()
                    db.execute('INSERT OR REPLACE INTO chunks VALUES(?,?,?,?,?,?,?,?,?)',(ident,scope,'games',sid,row['started'],str(path.relative_to(self.root)),text,checksum,vec))
                    db.execute('DELETE FROM lexical WHERE id=?',(ident,))
                    db.execute('INSERT INTO lexical VALUES(?,?,?)',(ident,scope,terms(text)))
                db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',('doc:'+scope+':'+sid,checksum))
                db.execute('INSERT OR REPLACE INTO metadata VALUES(?,?)',('last_sync',str(time.time())))
            total+=1
        return total
    def search(self,scope,query,session='',day='',limit=4,budget=2600):
        from bluefish_agent.telemetry import Tracer
        if not hasattr(self,'tracer'):self.tracer=Tracer(self.root/'traces.jsonl')
        with self.tracer.span('memory.retrieve',backend='sqlite-hybrid') as span:
            result=self._search(scope,query,session,day,limit,budget)
            span['result_count']=len(result)
            return result

    def _search(self,scope,query,session='',day='',limit=4,budget=2600):
        import sqlite_vec
        # No caching of relative references: their scope depends on last retrieval.
        relative=any(w in query for w in ('刚才','那局','这局','然后','后来','上局')) or session=='latest'
        with self.db() as db:
            revision=tuple(tuple(r) for r in db.execute("SELECT key,value FROM metadata WHERE key LIKE 'doc:%' ORDER BY key"))
        correction=self.root/'corrections.json'
        revision=(revision,correction.stat().st_mtime_ns if correction.exists() else 0)
        filters=(session,day,limit,budget)
        cached=self.cache.get(scope,revision,query,filters) if not relative else None
        if cached is not None:return json.loads(json.dumps(cached))
        vec=self.embed([query])[0]
        where='scope=? AND domain=?';args=[scope,'games']
        if session and session!='latest':where+=' AND session=?';args.append(session)
        if day:
            start=datetime.strptime(day,'%Y-%m-%d').replace(tzinfo=CN).timestamp()
            where+=' AND stamp>=? AND stamp<?';args.extend((start,start+86400))
        if any(w in query for w in ('猜数字','几A','几B')):where+=' AND text LIKE ?';args.append('%猜数字%')
        elif any(w in query for w in ('德州','加注','筹码','扑克')):where+=' AND text LIKE ?';args.append('%德州扑克%')
        with self.db() as db:
            if session=='latest' or any(w in query for w in ('刚才','上局','上一局','最近一局','这局','那局','然后呢','后来呢')):
                route=db.execute('SELECT session FROM routes WHERE scope=? AND stamp>?',(scope,time.time()-1200)).fetchone()
                latest=db.execute('SELECT session FROM chunks WHERE '+where+' ORDER BY stamp DESC LIMIT 1',args).fetchone()
                chosen=(route if route and any(w in query for w in ('那局','然后呢','后来呢')) else latest)
                if chosen:where+=' AND session=?';args.append(chosen[0])
            db.enable_load_extension(True);sqlite_vec.load(db);db.enable_load_extension(False)
            rows=[dict(r) for r in db.execute('SELECT *,1-vec_distance_cosine(embedding,?) AS similarity FROM chunks WHERE '+where+' ORDER BY similarity DESC LIMIT 30',[vec]+args)]
            tokens=terms(query).split()[:60];match=' OR '.join('"'+t.replace('"','')+'"' for t in tokens)
            lexical=[r[0] for r in db.execute('SELECT id FROM lexical WHERE lexical MATCH ? AND scope=? ORDER BY bm25(lexical) LIMIT 30',(match,scope))] if match else []
            # Fetch lexical-only hits under the SAME scope/date/session filters.
            keyword_rows=[]
            if lexical:
                found={r['id']:dict(r) for r in db.execute('SELECT *,1-vec_distance_cosine(embedding,?) AS similarity FROM chunks WHERE '+where+' AND id IN ('+','.join('?' for _ in lexical)+')',[vec]+args+lexical)}
                keyword_rows=[found[i] for i in lexical if i in found]
            from bluefish_agent.retrieval import reciprocal_rank_fusion
            rows=reciprocal_rank_fusion(keyword_rows,[r for r in rows if r['similarity']>=.42],limit=60)
            corrections=self.corrections()
            picked=[];size=0
            for row in rows:
                correction=corrections.get(row['id'],{})
                if correction.get('hidden'):continue
                if correction.get('text'):row['text']='【用户纠正，以此为准】'+correction['text']+'\n原始记录：'+row['text']
                if row['similarity']<.42 and row['id'] not in lexical:continue
                if size+len(row['text'])>budget:continue
                picked.append({k:row[k] for k in ('id','session','path','text','similarity')});size+=len(row['text'])
                if len(picked)>=limit:break
            if picked:db.execute('INSERT OR REPLACE INTO routes VALUES(?,?,?)',(scope,picked[0]['session'],time.time()))
            db.execute('INSERT INTO queries VALUES(?,?,?,?,?)',(time.time(),scope,query[:300],json.dumps(picked,ensure_ascii=False),size))
            db.execute('DELETE FROM queries WHERE at<?',(time.time()-7*86400,))
        if not relative:self.cache.put(scope,revision,query,json.loads(json.dumps(picked)),filters)
        return picked
    def corrections(self):
        path=self.root/'corrections.json'
        return json.loads(path.read_text('utf-8')) if path.exists() else {}
    def correct(self,ident,text='',hidden=False):
        if not isinstance(text,str) or len(text)>1000 or type(hidden) is not bool:raise ValueError('纠正内容最多1000字')
        with self.db() as db:
            if not db.execute('SELECT 1 FROM chunks WHERE id=?',(ident,)).fetchone():raise ValueError('记忆片段不存在')
        data=self.corrections();data[ident]={'text':text,'hidden':hidden,'at':time.time()}
        path=self.root/'corrections.json';tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),'utf-8');tmp.replace(path)
        return True
    def status(self):
        with self.db() as db:
            return {'chunks':db.execute('SELECT count(*) FROM chunks').fetchone()[0],
                'documents':db.execute('SELECT count(DISTINCT path) FROM chunks').fetchone()[0],
                'model':MODEL,'directory':str(self.root),'last_sync':dict(db.execute('SELECT key,value FROM metadata WHERE key="last_sync"')),
                'recent_queries':[dict(r) for r in db.execute('SELECT at,query,chars,results FROM queries ORDER BY at DESC LIMIT 8')]}
