"""Assistant-owned project records and bounded conversation context."""
import time,uuid,json,re


class Projects:
    def __init__(self,store,conversations):
        self.store=store;self.conversations=conversations
        with store.db() as db:db.executescript('''
          CREATE TABLE IF NOT EXISTS assistant_projects(id TEXT PRIMARY KEY,scope TEXT NOT NULL,name TEXT NOT NULL,brief TEXT NOT NULL,updated REAL NOT NULL,UNIQUE(scope,name));
          CREATE TABLE IF NOT EXISTS project_chats(conversation TEXT PRIMARY KEY,project TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS project_executors(project TEXT PRIMARY KEY,conversation TEXT UNIQUE NOT NULL);
          CREATE TABLE IF NOT EXISTS isolated_executors(job TEXT PRIMARY KEY,conversation TEXT UNIQUE NOT NULL);
          CREATE TABLE IF NOT EXISTS assistant_messages(id INTEGER PRIMARY KEY,scope TEXT NOT NULL,conversation TEXT NOT NULL,source_key TEXT NOT NULL,role TEXT NOT NULL,text TEXT NOT NULL,created REAL NOT NULL,UNIQUE(scope,source_key));
          CREATE INDEX IF NOT EXISTS assistant_context ON assistant_messages(scope,conversation,id);
          CREATE TABLE IF NOT EXISTS assistant_decisions(job TEXT PRIMARY KEY,data TEXT NOT NULL);
        ''')

    def get(self,scope,identity):
        with self.store.db() as db:row=db.execute('SELECT * FROM assistant_projects WHERE scope=? AND id=?',(scope,identity)).fetchone()
        if not row:raise ValueError('项目不存在或不属于此管理员')
        return dict(row)

    def list(self,scope):
        with self.store.db() as db:return [dict(r) for r in db.execute('SELECT * FROM assistant_projects WHERE scope=? ORDER BY updated DESC',(scope,))]

    def board_conversations(self):
        # Local authenticated operator view; conversation APIs still enforce scope.
        with self.store.db() as db:return [dict(r) for r in db.execute('SELECT c.id,c.title,c.workspace,c.session_id,c.active,c.mode,p.project AS project_id,x.session_id AS execution_session_id,x.workspace AS execution_workspace,x.mode AS execution_mode,x.title AS execution_title FROM shared_conversations c LEFT JOIN project_chats p ON p.conversation=c.id LEFT JOIN project_executors e ON e.project=p.project LEFT JOIN shared_conversations x ON x.id=e.conversation WHERE NOT EXISTS(SELECT 1 FROM isolated_executors i WHERE i.conversation=c.id) AND NOT EXISTS(SELECT 1 FROM project_executors excluded WHERE excluded.conversation=c.id) ORDER BY c.active DESC,c.rowid DESC LIMIT 30')]

    def create(self,scope,name,brief=''):
        if not scope or not isinstance(name,str) or not 1<=len(name.strip())<=80 or not isinstance(brief,str) or len(brief)>4000:raise ValueError('项目名称1至80字，背景最多4000字')
        with self.store.db() as db:
            db.execute('INSERT OR IGNORE INTO assistant_projects VALUES(?,?,?,?,?)',(uuid.uuid4().hex,scope,name.strip(),brief,time.time()))
            return dict(db.execute('SELECT * FROM assistant_projects WHERE scope=? AND name=?',(scope,name.strip())).fetchone())

    def update(self,scope,identity,brief):
        self.get(scope,identity)
        if not isinstance(brief,str) or len(brief)>4000:raise ValueError('项目背景最多4000字')
        with self.store.db() as db:db.execute('UPDATE assistant_projects SET brief=?,updated=? WHERE id=?',(brief,time.time(),identity))
        return self.get(scope,identity)

    def for_conversation(self,scope,conversation):
        self.conversations.get(conversation,scope)
        with self.store.db() as db:row=db.execute('SELECT project FROM project_chats WHERE conversation=?',(conversation,)).fetchone()
        if row:return self.get(scope,row['project'])
        project=self.create(scope,'日常')
        self.bind(scope,project['id'],conversation)
        return project

    def bind(self,scope,project,conversation):
        self.get(scope,project);self.conversations.get(conversation,scope)
        with self.store.db() as db:
            old=db.execute('SELECT project FROM project_chats WHERE conversation=?',(conversation,)).fetchone()
            if old and old['project']!=project:raise ValueError('已有会话不能挪到另一项目，请新建会话')
            db.execute('INSERT OR IGNORE INTO project_chats VALUES(?,?)',(conversation,project))

    def select(self,scope,identity):
        project=self.get(scope,identity)
        with self.store.db() as db:row=db.execute('SELECT c.id FROM shared_conversations c JOIN project_chats p ON p.conversation=c.id WHERE c.scope=? AND p.project=? AND NOT EXISTS(SELECT 1 FROM isolated_executors i WHERE i.conversation=c.id) AND NOT EXISTS(SELECT 1 FROM project_executors e WHERE e.conversation=c.id) ORDER BY c.rowid DESC LIMIT 1',(scope,identity)).fetchone()
        if row:return self.conversations.select(row['id'],scope)
        conv=self.conversations.new(scope,project['name']);self.bind(scope,identity,conv['id']);return conv

    def append(self,scope,conversation,key,role,text):
        self.conversations.get(conversation,scope)
        if role not in ('user','assistant','tool'):raise ValueError('不支持的上下文角色')
        with self.store.db() as db:db.execute('INSERT OR IGNORE INTO assistant_messages(scope,conversation,source_key,role,text,created) VALUES(?,?,?,?,?,?)',(scope,conversation,key,role,str(text)[:16000],time.time()))

    def recent(self,scope,conversation,budget=12000,exclude_key=''):
        self.conversations.get(conversation,scope)
        budget=max(0,min(int(budget),24000))
        with self.store.db() as db:rows=db.execute('SELECT role,text FROM assistant_messages WHERE scope=? AND conversation=? AND source_key!=? ORDER BY id DESC LIMIT 40',(scope,conversation,exclude_key)).fetchall()
        result=[]
        for row in rows:
            if budget<=0:break
            text=row['text'][-budget:];budget-=len(text)
            result.append({'role':row['role'],'content':text})
        return list(reversed(result))

    def decision(self,job,value=None):
        with self.store.db() as db:
            if value is not None:db.execute('INSERT OR IGNORE INTO assistant_decisions VALUES(?,?)',(job,json.dumps(value,ensure_ascii=False)))
            row=db.execute('SELECT data FROM assistant_decisions WHERE job=?',(job,)).fetchone()
        return json.loads(row['data']) if row else None

    def bootstrap(self,scope):
        from .task_context import context
        for job in reversed(self.store.list(scope,limit=100)):
            conv=context(self.store,job['id']).get('conversation_id')
            if not conv:continue
            self.for_conversation(scope,conv)
            self.append(scope,conv,job['id']+':user','user',job['task'])
            if job['state']=='completed' and job['summary']:self.append(scope,conv,job['id']+':assistant','assistant',job['summary'])

    def search(self,scope,project,query,limit=6):
        self.get(scope,project)
        if not isinstance(query,str) or not 1<=len(query)<=300:raise ValueError('检索词1至300字')
        terms=set(re.findall(r'[A-Za-z0-9_]+',query.lower()))
        for word in re.findall(r'[\u4e00-\u9fff]+',query):terms.update(word[i:i+2] for i in range(len(word)-1))
        if not terms:terms={query.lower()}
        # This is a bounded local lexical archive lookup, not vector retrieval.
        with self.store.db() as db:rows=db.execute('SELECT m.id,m.role,m.text FROM assistant_messages m JOIN project_chats p ON p.conversation=m.conversation WHERE m.scope=? AND p.project=? ORDER BY m.id DESC LIMIT 1000',(scope,project)).fetchall()
        scored=[(sum(t in r['text'].lower() for t in terms),r) for r in rows]
        scored.sort(key=lambda x:(x[0],x[1]['id']),reverse=True)
        from .task_archive import TaskArchive
        return {'success':True,'source':'assistant_project_archive','records':[{'source_id':'assistant-message:'+str(r['id']),'role':r['role'],'text':r['text'][:1800]} for score,r in scored[:max(1,min(int(limit),6))] if score>0], 'documents':TaskArchive(self.store,self.conversations.workspaces).search(scope,project,query)}
