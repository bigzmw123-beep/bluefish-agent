from contextlib import closing
from pathlib import Path
import hashlib,hmac,json,secrets,sqlite3,time

class AccessDenied(Exception):pass

class Policies:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript('''CREATE TABLE IF NOT EXISTS clients(id TEXT PRIMARY KEY,key_hash TEXT,capabilities TEXT,scopes TEXT,quota INTEGER,enabled INTEGER);
            CREATE TABLE IF NOT EXISTS audit(at REAL,client TEXT,capability TEXT,outcome TEXT);''')
    def issue(self,client,capabilities,scopes,quota=60):
        key=secrets.token_urlsafe(40)
        if not client or quota<1 or '*' in scopes:raise ValueError('Explicit scopes required')
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('INSERT INTO clients VALUES(?,?,?,?,?,1)',(client,hashlib.sha256(key.encode()).hexdigest(),json.dumps(capabilities),json.dumps(scopes),quota))
        return key
    def authorize(self,key,capability,scope):
        digest=hashlib.sha256(key.encode()).hexdigest();now=time.time()
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('BEGIN IMMEDIATE')
            clients=db.execute('SELECT * FROM clients').fetchall()
            row=next((r for r in clients if hmac.compare_digest(r[1],digest)),None)
            if not row:raise AccessDenied('Unknown client')
            used=db.execute("SELECT count(*) FROM audit WHERE client=? AND at>? AND outcome='allowed'",(row[0],now-60)).fetchone()[0]
            allowed=row[5] and capability in json.loads(row[2]) and scope in json.loads(row[3]) and used<row[4]
            db.execute('INSERT INTO audit VALUES(?,?,?,?)',(now,row[0],capability,'allowed' if allowed else 'denied'))
        if not allowed:raise AccessDenied('Capability, scope or rate limit denied')
        return row[0]
    def identify(self,key):
        digest=hashlib.sha256(key.encode()).hexdigest()
        with closing(sqlite3.connect(self.path)) as db:
            rows=db.execute('SELECT id,key_hash,enabled FROM clients').fetchall()
        row=next((r for r in rows if r[2] and hmac.compare_digest(r[1],digest)),None)
        if not row:raise AccessDenied('Unknown or revoked client')
        return row[0]
    def revoke(self,client):
        with closing(sqlite3.connect(self.path)) as db,db:db.execute('UPDATE clients SET enabled=0 WHERE id=?',(client,))
