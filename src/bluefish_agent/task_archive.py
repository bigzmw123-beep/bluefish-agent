"""Rebuildable, scoped artifact index. Never injects entire files into execution."""
from pathlib import Path
import hashlib,re,time
from .assistant import confined
from .task_context import context

class TaskArchive:
    def __init__(self,store,workspaces):
        self.store=store;self.workspaces=Path(workspaces)
        with store.db() as db:db.executescript('CREATE TABLE IF NOT EXISTS task_documents(id TEXT PRIMARY KEY,scope TEXT,project TEXT,job TEXT,name TEXT,path TEXT,sha256 TEXT,text TEXT,updated REAL);CREATE INDEX IF NOT EXISTS task_document_scope ON task_documents(scope,project,updated);')
    def index(self,job):
        spec=context(self.store,job['id']);project=spec.get('project_id')
        if not project or job['state'] not in ('completed','partial'):return
        for artifact in job['artifacts']:
            if Path(artifact['name']).suffix.lower() not in ('.md','.txt','.json','.csv','.py','.js','.ts','.html','.sql'):continue
            path=confined(self.workspaces/job['id'],self.workspaces/job['id']/artifact['relative_path'])
            if path.stat().st_size>512000:continue
            raw=path.read_bytes()
            if hashlib.sha256(raw).hexdigest()!=artifact['sha256']:continue
            try:text=raw.decode('utf-8-sig')[:32000]
            except UnicodeError:continue
            with self.store.db() as db:db.execute('INSERT INTO task_documents VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET text=excluded.text,updated=excluded.updated',(job['id']+':'+artifact['relative_path'],job['scope'],project,job['id'],artifact['name'],artifact['relative_path'],artifact['sha256'],text,job['updated']))
    def search(self,scope,project,query,limit=4):
        words=re.findall(r'[a-zA-Z0-9_.]+',query.lower())
        for word in re.findall(r'[\u4e00-\u9fff]+',query):words.extend(word[i:i+2] for i in range(len(word)-1))
        words=list(dict.fromkeys(words))[:16]
        if not words:return []
        clauses=' OR '.join('(lower(name) LIKE ? ESCAPE "!" OR lower(text) LIKE ? ESCAPE "!")' for _ in words)
        values=[scope,project]
        for word in words:
            escaped=word.replace('!','!!').replace('%','!%').replace('_','!_');values.extend(['%'+escaped+'%']*2)
        with self.store.db() as db:rows=db.execute('SELECT * FROM task_documents WHERE scope=? AND project=? AND ('+clauses+') ORDER BY updated DESC LIMIT 50',values).fetchall()
        ranked=sorted(rows,key=lambda r:sum(w in (r['name']+' '+r['text']).lower() for w in words),reverse=True);results=[]
        for row in ranked[:min(max(1,limit),4)]:
            path=confined(self.workspaces/row['job'],self.workspaces/row['job']/row['path'])
            try:
                if path.stat().st_size>512000:continue
                raw=path.read_bytes()
            except OSError:continue
            if hashlib.sha256(raw).hexdigest()!=row['sha256']:continue
            positions=[row['text'].lower().find(w) for w in words if w in row['text'].lower()];offset=max(0,min(positions,default=0)-150)
            results.append({'source_id':'task-document:'+row['id'],'file':row['name'],'sha256':row['sha256'],'text':row['text'][offset:offset+1800],'retrieval':'bounded_lexical_artifact_index'})
        return results
