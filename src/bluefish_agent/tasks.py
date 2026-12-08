"""Durable fixed-plan execution. Writes with unknown outcomes never auto-replay."""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
import asyncio,json,sqlite3,time,uuid,re

class UncertainWrite(Exception):pass
class TaskBusy(Exception):pass
@dataclass(frozen=True)
class Step:
    name:str
    write:bool=False
    retries:int=1
    timeout:float=30

class Engine:
    def __init__(self,path,steps,handlers,tracer=None):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        self.steps=steps;self.handlers=handlers;self.tracer=tracer
        if len(steps)>32 or any(not 0<s.timeout<=120 or not 0<=s.retries<=2 for s in steps):raise ValueError('Invalid plan bounds')
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY,input TEXT,plan TEXT,state TEXT,cancel INTEGER DEFAULT 0,lease TEXT,lease_until REAL);
            CREATE TABLE IF NOT EXISTS steps(task TEXT,position INTEGER,name TEXT,write_op INTEGER,state TEXT,result TEXT,attempts INTEGER DEFAULT 0,PRIMARY KEY(task,position));''')
    def create(self,payload,identity=None):
        identity=identity or uuid.uuid4().hex;plan=json.dumps([(s.name,s.write,s.retries,s.timeout) for s in self.steps])
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}',identity):raise ValueError('Invalid task identifier')
        if len(json.dumps(payload))>65536:raise ValueError('Task input too large')
        with closing(sqlite3.connect(self.path)) as db,db:
            old=db.execute('SELECT input,plan FROM tasks WHERE id=?',(identity,)).fetchone()
            if old:
                if old!=(json.dumps(payload,sort_keys=True),plan):raise ValueError('Idempotency key reused with different input')
                return identity
            db.execute('INSERT INTO tasks VALUES(?,?,?,\'pending\',0,NULL,0)',(identity,json.dumps(payload,sort_keys=True),plan))
            for n,s in enumerate(self.steps):db.execute('INSERT INTO steps VALUES(?,?,?,?,\'pending\',NULL,0)',(identity,n,s.name,int(s.write)))
        return identity
    def snapshot(self,identity):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory=sqlite3.Row;task=db.execute('SELECT * FROM tasks WHERE id=?',(identity,)).fetchone()
            if not task:raise KeyError(identity)
            return {'task':dict(task),'steps':[dict(r) for r in db.execute('SELECT * FROM steps WHERE task=? ORDER BY position',(identity,))]}
    def cancel(self,identity):
        with closing(sqlite3.connect(self.path)) as db,db:db.execute('UPDATE tasks SET cancel=1 WHERE id=?',(identity,))
    def resolve(self,identity,position,verified_result):
        """An operator must verify the external receipt before calling this."""
        with closing(sqlite3.connect(self.path)) as db,db:
            row=db.execute('SELECT state FROM steps WHERE task=? AND position=?',(identity,position)).fetchone()
            if not row or row[0]!='uncertain':raise ValueError('Only uncertain writes can be manually resolved')
            db.execute("UPDATE steps SET state='done',result=? WHERE task=? AND position=?",(json.dumps(verified_result),identity,position))
            db.execute("UPDATE tasks SET state='pending' WHERE id=?",(identity,))
    async def run(self,identity):
        owner=uuid.uuid4().hex
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT lease_until,plan FROM tasks WHERE id=?',(identity,)).fetchone()
            if not row:raise KeyError(identity)
            if row[0]>time.time():raise TaskBusy(identity)
            if row[1]!=json.dumps([(s.name,s.write,s.retries,s.timeout) for s in self.steps]):raise ValueError('Plan changed; explicit migration required')
            db.execute('UPDATE tasks SET lease=?,lease_until=? WHERE id=?',(owner,time.time()+300,identity))
        try:
            for index,step in enumerate(self.steps):
                snapshot=self.snapshot(identity)
                if snapshot['task']['cancel']:
                    self._state(identity,'cancelled');return self.snapshot(identity)
                row=snapshot['steps'][index]
                if row['state']=='done':continue
                if row['state']=='uncertain' or (step.write and row['state']=='running'):
                    self._step(identity,index,'uncertain');self._state(identity,'attention');raise UncertainWrite(step.name)
                for attempt in range(step.retries+1 if not step.write else 1):
                    with closing(sqlite3.connect(self.path)) as db,db:
                        db.execute('UPDATE tasks SET lease_until=? WHERE id=? AND lease=?',(time.time()+step.timeout+30,identity,owner))
                    self._step(identity,index,'running',increment=True)
                    context={'task_id':identity,'input':json.loads(snapshot['task']['input']),
                             'results':{r['name']:json.loads(r['result']) for r in self.snapshot(identity)['steps'] if r['state']=='done'}}
                    try:
                        if self.tracer:
                            with self.tracer.span('task.step',trace_id=identity,task_id=identity,step=step.name,attempt=attempt+1):
                                result=await asyncio.wait_for(self.handlers[step.name](context),step.timeout)
                        else:result=await asyncio.wait_for(self.handlers[step.name](context),step.timeout)
                        json.dumps(result)
                    except BaseException:
                        self._step(identity,index,'uncertain' if step.write else 'failed')
                        self._state(identity,'attention' if step.write else 'failed')
                        if step.write:raise UncertainWrite(step.name) from None
                        if attempt>=step.retries or isinstance(__import__('sys').exception(),asyncio.CancelledError):raise
                    else:self._step(identity,index,'done',result);break
            self._state(identity,'done');return self.snapshot(identity)
        finally:
            with closing(sqlite3.connect(self.path)) as db,db:db.execute('UPDATE tasks SET lease=NULL,lease_until=0 WHERE id=? AND lease=?',(identity,owner))
    def _state(self,identity,state):
        with closing(sqlite3.connect(self.path)) as db,db:db.execute('UPDATE tasks SET state=? WHERE id=?',(state,identity))
    def _step(self,identity,position,state,result=None,increment=False):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('UPDATE steps SET state=?,result=?,attempts=attempts+? WHERE task=? AND position=?',(state,json.dumps(result) if state=='done' else None,int(increment),identity,position))
