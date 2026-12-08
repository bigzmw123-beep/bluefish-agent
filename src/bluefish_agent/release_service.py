"""Reviewed local/GitHub delivery, independent of dialogue, workflows and DSH."""
from pathlib import Path
import hashlib,json,re,time,urllib.parse,urllib.request,threading
from .github_delivery import GitHub,ApiFailure

class Releases:
    def __init__(self,repositories,github=None):
        self.repositories=repositories;self.store=repositories.store;self.github=github or GitHub()
        with self.store.db() as db:db.executescript('''CREATE TABLE IF NOT EXISTS release_snapshots(id TEXT PRIMARY KEY,scope TEXT,project TEXT,payload TEXT,auto_until REAL DEFAULT 0,auto_state TEXT DEFAULT '',updated REAL);CREATE TABLE IF NOT EXISTS release_effects(release TEXT,action TEXT,state TEXT,result TEXT,error TEXT,updated REAL,PRIMARY KEY(release,action));''')
        with self.store.db() as db:db.execute("CREATE TABLE IF NOT EXISTS release_notices(release TEXT PRIMARY KEY,scope TEXT,url TEXT,state TEXT NOT NULL DEFAULT 'pending')")
        with self.store.db() as db:db.execute('CREATE TABLE IF NOT EXISTS release_audit(id INTEGER PRIMARY KEY,release TEXT,action TEXT,state TEXT,result TEXT,error TEXT,created REAL)')
    def lock(self,scope,project):return self.repositories.locks.setdefault((str(self.repositories.base),scope,project),threading.RLock())
    def destination(self,record,target):
        try:raw=self.repositories.git(target,'remote','get-url','origin').decode().strip()
        except ValueError:return {'remote':'','repository':''}
        match=re.fullmatch(r'(?:https://github\.com/|git@github\.com:)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?',raw)
        if match:
            repository=match[1];GitHub.path(repository)
            return {'remote':'https://github.com/'+repository+'.git','repository':repository}
        if '://' in raw or '@' in raw or raw.startswith(('\\\\','//')):raise ValueError('远程仅支持无嵌入凭据的GitHub地址或本机Git仓库')
        path=Path(raw);path=(Path(record['source'])/path).resolve() if not path.is_absolute() else path.resolve()
        if not path.is_dir():raise ValueError('本机远程仓库不存在')
        return {'remote':str(path),'repository':''}
    def get(self,scope,project,identity):
        with self.store.db() as db:
            row=db.execute('SELECT * FROM release_snapshots WHERE id=? AND scope=? AND project=?',(identity,scope,project)).fetchone()
            if not row:raise ValueError('交付快照不存在或不属于此项目')
            value=dict(row);value['payload']=json.loads(value['payload']);value['effects']={r['action']:{'state':r['state'],'result':json.loads(r['result']),'error':r['error']} for r in db.execute('SELECT * FROM release_effects WHERE release=?',(identity,))}
            value['audit']=[{k:r[k] for k in ('action','state','error','created')} for r in db.execute('SELECT * FROM release_audit WHERE release=? ORDER BY id DESC LIMIT 40',(identity,))]
        return value
    def list(self,scope,project):
        with self.store.db() as db:rows=db.execute('SELECT id FROM release_snapshots WHERE scope=? AND project=? ORDER BY updated DESC LIMIT 20',(scope,project)).fetchall()
        return [self.get(scope,project,r['id']) for r in rows]
    def snapshot(self,scope,project,title='BlueFish project update',body='',base_branch='',allow_no_checks=False):
        if not isinstance(title,str) or not 1<=len(title.strip())<=200 or not isinstance(body,str) or len(body)>6000:raise ValueError('提交标题1至200字，PR说明最多6000字')
        if re.search(r'sk-[A-Za-z0-9]{24,}|gh[pousr]_[A-Za-z0-9]{24,}|github_pat_[A-Za-z0-9_]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----',title+'\n'+body):raise ValueError('标题或说明疑似含密钥，请先移除')
        with self.lock(scope,project):
            package=self.repositories.deliver(scope,project);record,target=self.repositories.checked(scope,project)
            source_branch=self.repositories.git(record['source'],'branch','--show-current').decode().strip();base_branch=base_branch or source_branch
            if not base_branch:raise ValueError('请指定目标分支')
            self.repositories.git(target,'check-ref-format','--branch',base_branch)
            payload={'workspace':record['id'],'delivery':package['id'],'patch_sha256':package['sha256'],'files':package['files'],'head':self.repositories.git(target,'rev-parse','HEAD').decode().strip(),'tree':self.repositories.git(target,'write-tree').decode().strip(),'branch':record['branch'],'base_commit':record['base_commit'],'source_branch':source_branch,'base_branch':base_branch,'title':title.strip(),'body':body or 'BlueFish 工作副本交付。\n\n改动文件：\n'+'\n'.join('- '+n for n in package['files']),**self.destination(record,target)}
            payload['allow_no_checks']=bool(allow_no_checks)
            payload['source_head']=self.repositories.git(record['source'],'rev-parse','HEAD').decode().strip()
            identity=hashlib.sha256(json.dumps({'scope':scope,'project':project,'payload':payload},sort_keys=True,ensure_ascii=False).encode()).hexdigest()[:32]
            with self.store.db() as db:db.execute('INSERT OR IGNORE INTO release_snapshots(id,scope,project,payload,updated) VALUES(?,?,?,?,?)',(identity,scope,project,json.dumps(payload,ensure_ascii=False),time.time()))
            return self.get(scope,project,identity)
    def effect(self,snapshot,action,perform,reconcile):
        identity=snapshot['id']
        with self.store.db() as db:old=db.execute('SELECT * FROM release_effects WHERE release=? AND action=?',(identity,action)).fetchone()
        if old:
            if old['state']=='done':return json.loads(old['result'])
            found=reconcile()
            if found:return self.save_effect(identity,action,'done',found)
            if old['state'] not in ('rejected','retry_authorized'):raise ValueError('此前操作结果未知，已停止自动重复；请核对交付状态')
        self.save_effect(identity,action,'sending',{})
        try:
            result=perform()
            if not isinstance(result,dict):raise ValueError('交付服务缺少结果回执')
        except Exception as error:
            state='rejected' if isinstance(error,ApiFailure) and 400<=error.status<500 else 'uncertain'
            self.save_effect(identity,action,state,{},type(error).__name__)
            raise ValueError('交付操作未确认，请查询状态；不会盲目重复写入') from None
        return self.save_effect(identity,action,'done',result)
    def save_effect(self,identity,action,state,result,error=''):
        with self.store.db() as db:
            db.execute('INSERT INTO release_effects VALUES(?,?,?,?,?,?) ON CONFLICT(release,action) DO UPDATE SET state=excluded.state,result=excluded.result,error=excluded.error,updated=excluded.updated',(identity,action,state,json.dumps(result),error,time.time()))
            db.execute('INSERT INTO release_audit(release,action,state,result,error,created) VALUES(?,?,?,?,?,?)',(identity,action,state,json.dumps(result),error,time.time()))
        return result
    def authorize_retry(self,scope,project,identity,action,confirmed_not_applied=False):
        if confirmed_not_applied is not True:raise ValueError('须先人工核对远端或本地结果，不能由模型假定未执行')
        with self.lock(scope,project):
            snapshot=self.get(scope,project,identity);old=snapshot['effects'].get(action)
            if not old or old['state'] not in ('sending','uncertain'):raise ValueError('该动作没有待核对的未知结果')
            self.save_effect(identity,action,'retry_authorized',{},'owner_reviewed_result')
            return {'retry_authorized':True,'action':action}
    def receipt(self,snapshot,action):
        effect=self.get(snapshot['scope'],snapshot['project'],snapshot['id'])['effects'].get(action)
        if not effect or effect['state']!='done':raise ValueError('请先完成 '+action)
        return effect['result']
    def committed(self,snapshot):return self.receipt(snapshot,'commit')['sha']
    def verify_remote(self,snapshot):
        p=snapshot['payload'];record,target=self.repositories.checked(snapshot['scope'],snapshot['project'])
        if self.destination(record,target)!={'remote':p['remote'],'repository':p['repository']}:raise ValueError('远程地址已变化，请重新核对')
        if not p['remote']:raise ValueError('仓库尚未配置origin远程')
        if p['repository']:
            metadata=self.github.request('GET',GitHub.path(p['repository']))
            if metadata.get('full_name','').lower()!=p['repository'].lower():raise ValueError('GitHub仓库归属已变化')
        return record,target
    def commit(self,scope,project,identity):
        with self.lock(scope,project):
            s=self.get(scope,project,identity);p=s['payload'];self.repositories.idle(scope,project);record,target=self.repositories.checked(scope,project)
            if s['effects'].get('commit',{}).get('state')=='done':return self.receipt(s,'commit')
            marker='BlueFish-Release: '+identity
            def reconcile():
                head=self.repositories.git(target,'rev-parse','HEAD').decode().strip();message=self.repositories.git(target,'log','-1','--format=%B').decode()
                return {'sha':head} if (marker in message or head==p['head']) and self.repositories.git(target,'rev-parse','HEAD^{tree}').decode().strip()==p['tree'] else None
            old=s['effects'].get('commit')
            if old:
                found=reconcile()
                if found:return self.save_effect(identity,'commit','done',found)
            if old and old['state'] not in ('rejected','retry_authorized'):return self.effect(s,'commit',lambda:None,reconcile)
            package=self.repositories.deliver(scope,project)
            if package['sha256']!=p['patch_sha256'] or self.repositories.git(target,'write-tree').decode().strip()!=p['tree'] or self.repositories.git(target,'rev-parse','HEAD').decode().strip()!=p['head']:raise ValueError('工作副本已变化，请先生成新的交付快照')
            def perform():
                if self.repositories.git(target,'rev-parse','HEAD^{tree}').decode().strip()==p['tree']:return {'sha':p['head'],'existing_commit':True}
                self.repositories.git(target,'-c','user.name=BlueFish Agent','-c','user.email=bluefish-agent@localhost.invalid','commit','-m',p['title']+'\n\n'+marker)
                return {'sha':self.repositories.git(target,'rev-parse','HEAD').decode().strip()}
            return self.effect(s,'commit',perform,reconcile)
    def proxy(self):
        value=urllib.request.getproxies().get('https')
        return ('-c','http.proxy='+value) if value else ()
    def push(self,scope,project,identity):
        with self.lock(scope,project):
            s=self.get(scope,project,identity);p=s['payload'];sha=self.committed(s)
            if s['effects'].get('push',{}).get('state')=='done':return self.receipt(s,'push')
            record,target=self.verify_remote(s);self.repositories.idle(scope,project)
            def reconcile():
                remote=self.repositories.git(target,*self.proxy(),'ls-remote','--heads',p['remote'],'refs/heads/'+p['branch']).decode().split()
                return {'sha':sha,'branch':p['branch']} if remote and remote[0]==sha else None
            def perform():
                self.repositories.git(target,*self.proxy(),'push',p['remote'],sha+':refs/heads/'+p['branch'])
                return {'sha':sha,'branch':p['branch']}
            return self.effect(s,'push',perform,reconcile)
    def pull_request(self,scope,project,identity):
        with self.lock(scope,project):
            s=self.get(scope,project,identity);p=s['payload'];sha=self.committed(s);self.receipt(s,'push')
            if not p['repository']:raise ValueError('PR仅支持GitHub远程')
            self.verify_remote(s)
            def reconcile():
                for pr in self.github.find_pull(p['repository'],p['branch'],p['base_branch']):
                    if pr['head']['sha']==sha and pr['base']['ref']==p['base_branch']:return {'number':pr['number'],'url':pr['html_url'],'sha':sha}
            found=reconcile()
            if found:return self.save_effect(identity,'pr','done',found)
            def perform():
                pr=self.github.create_pull(p['repository'],p['title'],p['body'],p['branch'],p['base_branch'])
                return {'number':pr['number'],'url':pr['html_url'],'sha':sha}
            return self.effect(s,'pr',perform,reconcile)
    def merge(self,scope,project,identity,_automatic=False):
        with self.lock(scope,project):
            s=self.get(scope,project,identity);p=s['payload'];sha=self.committed(s);pr=self.receipt(s,'pr');self.verify_remote(s)
            current=self.github.pull(p['repository'],pr['number'])
            if current['head']['sha']!=sha or current['head']['ref']!=p['branch'] or current['base']['ref']!=p['base_branch']:raise ValueError('PR提交或目标分支已变化，拒绝合并')
            def reconcile():
                value=self.github.pull(p['repository'],pr['number'])
                return {'merged':True,'sha':value['merge_commit_sha'],'url':pr['url']} if value.get('merged') and value['head']['sha']==sha else None
            if current.get('merged'):
                found=reconcile()
                if not found:raise ValueError('PR状态在核对期间发生变化')
                return self.save_effect(identity,'merge','done',found)
            checks=self.github.checks(p['repository'],sha)
            ready=checks['ready'] or p.get('allow_no_checks',False) and checks['count']==0 and checks.get('complete',False)
            if current.get('draft') or not ready:return {'merged':False,'waiting_for_checks':True,'checks':checks}
            if _automatic:
                latest=self.get(scope,project,identity)
                if latest['auto_state']!='waiting' or time.time()>latest['auto_until']:return {'merged':False,'stopped':True}
            def perform():
                value=self.github.merge(p['repository'],pr['number'],sha)
                if not value.get('merged'):raise ValueError('GitHub未确认合并')
                return {'merged':True,'sha':value['sha'],'url':pr['url']}
            return self.effect(s,'merge',perform,reconcile)
    def publish(self,scope,project,identity,auto_merge=False):
        self.commit(scope,project,identity);self.push(scope,project,identity);self.pull_request(scope,project,identity)
        if auto_merge:
            with self.store.db() as db:db.execute("UPDATE release_snapshots SET auto_until=?,auto_state='waiting',updated=? WHERE id=?",(time.time()+3600,time.time(),identity))
        return self.get(scope,project,identity)
    def apply_local(self,scope,project,identity):
        with self.lock(scope,project):
            s=self.get(scope,project,identity);p=s['payload'];sha=self.committed(s);self.repositories.idle(scope,project);record,target=self.repositories.checked(scope,project);source=record['source']
            def reconcile():return {'sha':sha,'applied':True} if self.repositories.git(source,'rev-parse','HEAD').decode().strip()==sha else None
            old=s['effects'].get('apply')
            if old:
                found=reconcile()
                if found:return self.save_effect(identity,'apply','done',found)
            if old and old['state'] not in ('rejected','retry_authorized'):return self.effect(s,'apply',lambda:None,reconcile)
            if self.repositories.git(source,'status','--porcelain') or self.repositories.git(source,'rev-parse','HEAD').decode().strip()!=p.get('source_head',p['base_commit']) or self.repositories.git(source,'branch','--show-current').decode().strip()!=p['source_branch']:raise ValueError('源工作目录、分支或提交已变化，拒绝写回')
            try:self.repositories.git(source,'merge-base','--is-ancestor','HEAD',sha)
            except ValueError:raise ValueError('源历史无法快进到该提交，请重新核对项目') from None
            def perform():
                self.repositories.git(source,'merge','--ff-only',sha)
                return {'sha':sha,'applied':True}
            return self.effect(s,'apply',perform,reconcile)
    def sync_local(self,scope,project,identity):
        with self.lock(scope,project):
            s=self.get(scope,project,identity);p=s['payload'];self.receipt(s,'merge');record,target=self.verify_remote(s);source=record['source'];self.repositories.idle(scope,project)
            if self.repositories.git(source,'status','--porcelain') or self.repositories.git(source,'branch','--show-current').decode().strip()!=p['base_branch']:raise ValueError('源目录有未提交改动，或当前分支不是PR目标分支')
            merged=self.receipt(s,'merge')['sha']
            def reconcile():
                try:self.repositories.git(source,'merge-base','--is-ancestor',merged,'HEAD')
                except ValueError:return None
                return {'sha':self.repositories.git(source,'rev-parse','HEAD').decode().strip(),'target_sha':merged,'synced':True}
            def perform():
                ref='refs/bluefish/sync/'+identity;self.repositories.git(source,*self.proxy(),'fetch',p['remote'],p['base_branch']+':'+ref)
                self.repositories.git(source,'merge-base','--is-ancestor',merged,ref)
                self.repositories.git(source,'merge','--ff-only',merged)
                return {'sha':self.repositories.git(source,'rev-parse','HEAD').decode().strip(),'target_sha':merged,'synced':True}
            return self.effect(s,'sync',perform,reconcile)
    def tick(self,authorized=lambda scope:True):
        with self.store.db() as db:rows=db.execute("SELECT id,scope,project,auto_until FROM release_snapshots WHERE auto_state='waiting' ORDER BY updated LIMIT 10").fetchall()
        for row in rows:
            state='waiting'
            if time.time()>row['auto_until'] or not authorized(row['scope']):state='stopped'
            else:
                try:
                    if self.merge(row['scope'],row['project'],row['id'],_automatic=True).get('merged'):state='merged'
                except Exception:state='blocked'
            with self.store.db() as db:
                db.execute("UPDATE release_snapshots SET auto_state=?,updated=? WHERE id=? AND auto_state='waiting'",(state,time.time(),row['id']))
                if state=='merged':
                    result=self.receipt(self.get(row['scope'],row['project'],row['id']),'pr')
                    db.execute("INSERT OR IGNORE INTO release_notices(release,scope,url) VALUES(?,?,?)",(row['id'],row['scope'],result['url']))
    def claim_notice(self,scope):
        with self.store.db() as db:
            db.execute('BEGIN IMMEDIATE');row=db.execute("SELECT * FROM release_notices WHERE scope=? AND state='pending' LIMIT 1",(scope,)).fetchone()
            if not row:return None
            db.execute("UPDATE release_notices SET state='sending' WHERE release=?",(row['release'],));return dict(row)
    def notice_receipt(self,identity,confirmed):
        with self.store.db() as db:db.execute("UPDATE release_notices SET state=? WHERE release=? AND state='sending'",('delivered' if confirmed else 'uncertain',identity))
