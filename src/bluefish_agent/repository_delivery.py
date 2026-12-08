"""Owner-authorized Git worktrees and local patch delivery. No model or messaging API."""
from pathlib import Path
import hashlib,json,os,re,subprocess,time,uuid,threading
from .assistant import confined

class Repositories:
    locks={}
    def __init__(self,store,workspaces):
        self.store=store;self.base=Path(workspaces).resolve()/'repositories';self.base.mkdir(parents=True,exist_ok=True)
        self.hooks=self.base/'empty-hooks';self.hooks.mkdir(exist_ok=True)
        with store.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS repository_workspaces(id TEXT PRIMARY KEY,scope TEXT,project TEXT,source TEXT,container TEXT,repository TEXT,branch TEXT,base_commit TEXT,source_dirty INTEGER,created REAL,UNIQUE(scope,project));CREATE TABLE IF NOT EXISTS repository_deliveries(id TEXT PRIMARY KEY,workspace TEXT,sha256 TEXT,path TEXT,bytes INTEGER,created REAL);''')
    def git(self,repo,*args):
        env=os.environ.copy();env.update(GIT_TERMINAL_PROMPT='0',GCM_INTERACTIVE='never')
        result=subprocess.run(['git','--no-pager','-c','color.ui=false','-c','core.hooksPath='+str(self.hooks),'-C',str(repo),*args],capture_output=True,env=env,timeout=90,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if result.returncode:raise ValueError('Git操作未完成：'+result.stderr.decode('utf-8','replace')[:300])
        if len(result.stdout)>10*1024*1024:raise ValueError('差异过大，请拆分任务')
        return result.stdout
    def active(self,scope,project):
        with self.store.db() as db:row=db.execute('SELECT * FROM repository_workspaces WHERE scope=? AND project=?',(scope,project)).fetchone()
        return dict(row) if row else None
    def idle(self,scope,project):
        with self.store.db() as db:rows=db.execute("SELECT c.data FROM jobs j JOIN task_context c ON c.job=j.id WHERE j.scope=? AND j.state IN ('queued','running','cancelling')",(scope,)).fetchall()
        if any(json.loads(r['data']).get('project_id')==project for r in rows):raise ValueError('项目还有任务正在执行，请结束后再操作仓库')
        with self.store.db() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='goals'").fetchone() and db.execute("SELECT 1 FROM goals WHERE scope=? AND project=? AND state IN ('active','planning')",(scope,project)).fetchone():raise ValueError('请先暂停项目目标，再操作仓库')
    def prepare(self,scope,project,source):
        with self.locks.setdefault((str(self.base),scope,project),threading.RLock()):return self._prepare(scope,project,source)
    def _prepare(self,scope,project,source):
        self.idle(scope,project)
        source=Path(source).resolve()
        if not source.is_dir():raise ValueError('仓库目录不存在')
        actual=Path(self.git(source,'rev-parse','--show-toplevel').decode('utf-8').strip()).resolve()
        if source!=actual:raise ValueError('请指定Git仓库根目录')
        previous=self.active(scope,project)
        if previous:
            if Path(previous['source'])!=source:raise ValueError('当前项目已有授权仓库，请新建项目绑定另一个仓库')
            self.checked(scope,project)
            return previous
        identity=uuid.uuid4().hex;container=confined(self.base,self.base/identity);container.mkdir()
        target=container/'repo';branch='bluefish/'+identity[:12];commit=self.git(source,'rev-parse','HEAD').decode().strip()
        dirty=bool(self.git(source,'status','--porcelain'))
        self.git(source,'worktree','add','-b',branch,str(target),commit)
        with self.store.db() as db:db.execute('INSERT INTO repository_workspaces VALUES(?,?,?,?,?,?,?,?,?,?)',(identity,scope,project,str(source),str(container),str(target),branch,commit,int(dirty),time.time()))
        return self.active(scope,project)
    def checked(self,scope,project):
        record=self.active(scope,project)
        if not record:raise ValueError('项目尚未授权仓库，请先在面板填写路径并创建工作副本')
        target=confined(self.base,record['repository'])
        if not target.is_dir() or Path(self.git(target,'rev-parse','--show-toplevel').decode().strip()).resolve()!=target:raise ValueError('授权工作副本已移动或损坏')
        if self.git(target,'branch','--show-current').decode().strip()!=record['branch']:raise ValueError('工作副本已切换分支，请先核对授权分支')
        return record,target
    def status(self,scope,project):
        record,target=self.checked(scope,project)
        return {**record,'status':self.git(target,'status','--short').decode('utf-8','replace'),'source_uncommitted_changes_excluded':bool(record['source_dirty'])}
    def diff(self,scope,project):
        record,target=self.checked(scope,project)
        return {'workspace':record['id'],'tracked_diff':self.git(target,'diff','--no-ext-diff','--no-textconv',record['base_commit']).decode('utf-8','replace')[:100000],'untracked':self.git(target,'ls-files','--others','--exclude-standard').decode('utf-8','replace'),'note':'预览的tracked_diff不含未跟踪文件内容；交付时会包含新增文件。'}
    def deliver(self,scope,project):
        with self.locks.setdefault((str(self.base),scope,project),threading.RLock()):return self._deliver(scope,project)
    def _deliver(self,scope,project):
        self.idle(scope,project)
        record,target=self.checked(scope,project)
        paths=self.git(target,'diff','--name-only','-z',record['base_commit']).split(b'\0')+self.git(target,'ls-files','--others','--exclude-standard','-z').split(b'\0')
        names=list(dict.fromkeys(p.decode('utf-8') for p in paths if p))
        if not names:raise ValueError('工作副本暂无改动')
        if len(names)>200:raise ValueError('改动文件超过200份，请拆分交付')
        for name in names:
            path=confined(target,target/name)
            if re.search(r'(^|/)(?:\.env(?:\..*)?|[^/]*\.(?:pem|key)|credentials[^/]*)$',name,re.I):raise ValueError('交付包含凭据类文件，请先移除')
            if (target/name).is_symlink():raise ValueError('暂不交付符号链接')
        self.git(target,'add','--all')
        patch=self.git(target,'diff','--cached','--binary','--no-ext-diff','--no-textconv',record['base_commit'])
        if re.search(rb'(?:sk-[A-Za-z0-9]{24,}|gh[pousr]_[A-Za-z0-9]{24,}|github_pat_[A-Za-z0-9_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)',patch):raise ValueError('补丁疑似含密钥，请核对后移除')
        digest=hashlib.sha256(patch).hexdigest();identity=hashlib.sha256((record['id']+digest).encode()).hexdigest()[:32]
        path=confined(self.base,self.base/record['id']/'deliveries'/identity/'changes.patch');path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(patch)
        manifest={'id':identity,'workspace':record['id'],'base_commit':record['base_commit'],'branch':record['branch'],'files':names,'sha256':digest,'bytes':len(patch),'tests':'not_run_by_git_service','source_working_directory_untouched':True}
        (path.parent/'manifest.json').write_text(json.dumps(manifest,ensure_ascii=False,indent=2),'utf-8')
        with self.store.db() as db:db.execute('INSERT OR IGNORE INTO repository_deliveries VALUES(?,?,?,?,?,?)',(identity,record['id'],digest,str(path),len(patch),time.time()))
        return manifest
    def patch(self,scope,project,identity):
        record,target=self.checked(scope,project)
        with self.store.db() as db:row=db.execute('SELECT * FROM repository_deliveries WHERE id=? AND workspace=?',(identity,record['id'])).fetchone()
        if not row:raise ValueError('交付不存在或不属于此项目')
        path=confined(self.base,row['path']);raw=path.read_bytes()
        if len(raw)!=row['bytes'] or hashlib.sha256(raw).hexdigest()!=row['sha256']:raise ValueError('补丁已变化，不能下载')
        return path
