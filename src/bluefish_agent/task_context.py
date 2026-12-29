"""Immutable task inputs, revision snapshots and objective acceptance evidence."""
from pathlib import Path
import hashlib,json,re,uuid
from .path_utils import native_path
from .agent_core.jobs import TERMINAL

MAX_INPUT=10*1024*1024

def save_input(store,scope,name,raw,*,task_id=None):
    name=Path(name.replace('\\','/')).name
    if not name or name in ('.','..') or len(name)>160 or re.search(r'[\x00-\x1f:]',name):raise ValueError('附件名称无效')
    if len(raw)>MAX_INPUT:raise ValueError('单个附件最多10MB')
    with store.db() as db:
        if task_id:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS input_aliases(scope TEXT,task TEXT,name TEXT,digest TEXT,item TEXT,PRIMARY KEY(scope,task,name,digest))")
            key=(scope,task_id,name,hashlib.sha256(raw).hexdigest())
            existing=db.execute("SELECT i.data FROM input_aliases a JOIN task_inputs i ON a.item=i.id AND a.scope=i.scope WHERE a.scope=? AND a.task=? AND a.name=? AND a.digest=?",key).fetchone()
            if existing:
                item=json.loads(existing[0])
                if native_path(store.directory/'inputs'/item['id']/name).read_bytes()!=raw:
                    raise ValueError('附件副本校验失败')
                return item
        item=_write_input(store,scope,name,raw,db)
        if task_id:
            db.execute("INSERT INTO input_aliases VALUES(?,?,?,?,?)",(*key,item['id']))
        return item

def _write_input(store,scope,name,raw,db):
    identity=uuid.uuid4().hex
    path=native_path(store.directory/'inputs'/identity/name);path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    item={'id':identity,'name':name,'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}
    db.execute('INSERT INTO task_inputs VALUES(?,?,?)',(identity,scope,json.dumps(item,ensure_ascii=False)))
    return item

def input_items(store,scope,identities):
    if not isinstance(identities,list) or len(identities)>5:raise ValueError('每个任务最多5份附件')
    items=[]
    with store.db() as db:
        for identity in identities:
            row=db.execute('SELECT data FROM task_inputs WHERE id=? AND scope=?',(identity,scope)).fetchone()
            if not row:raise ValueError('附件不存在或不属于此会话')
            items.append(json.loads(row[0]))
    return items

def context(store,identity):
    with store.db() as db:
        row=db.execute('SELECT data FROM task_context WHERE job=?',(identity,)).fetchone()
    return json.loads(row[0]) if row else {}

def prepare_inputs(store,job,workspace,workspaces):
    from .assistant import confined
    spec=context(store,job['id']);copied=[]
    for item in input_items(store,job['scope'],spec.get('input_ids',[])):
        source=confined(store.directory/'inputs',store.directory/'inputs'/item['id']/item['name'])
        raw=native_path(source).read_bytes()
        if len(raw)!=item['bytes'] or hashlib.sha256(raw).hexdigest()!=item['sha256']:raise ValueError('输入附件已变化')
        target=workspace/'inputs'/item['id']/item['name'];native_path(target.parent).mkdir(parents=True,exist_ok=True);native_path(target).write_bytes(raw);copied.append(str(target.relative_to(workspace)))
    if spec.get('parent_id'):
        parent=store.get(spec['parent_id'],job['scope'])
        from .execution_materials import restore
        if restore(store,parent['id'],workspace):copied.append('原任务恢复文件及 resume_progress.json；核对后续办，不重复已完成操作')
        for item in parent['artifacts']:
            source=confined(workspaces/parent['id'],workspaces/parent['id']/item['relative_path'])
            raw=source.read_bytes()
            if len(raw)>MAX_INPUT or hashlib.sha256(raw).hexdigest()!=item['sha256']:raise ValueError('上一版文件已变化，未继续执行')
            target=workspace/'previous_outputs'/item['relative_path'];target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
        (workspace/'previous_task.md').write_text(parent['task']+'\n\n上一版结果：\n'+parent['summary'],'utf-8')
        copied.append('previous_task.md 与 previous_outputs/（上一版只读参考；新产物另存 outputs）')
    return copied

def assess(workspace,artifacts,receipt,rules):
    """Rules are explicit file requirements, not arbitrary executable assertions."""
    limitations=str(receipt.get('limitations') or '').strip()
    if limitations.strip('。.!！ ').lower() in ('无','没有','无未完成项','none','no limitations','n/a'):limitations=''
    checks=[]
    for rule in rules:
        name=rule['file'];item=next((a for a in artifacts if a['name']==name),None)
        ok=bool(item)
        if ok and rule.get('contains'):
            try:content=(workspace/item['relative_path']).read_text('utf-8')
            except UnicodeError:ok=False
            else:ok=all(word in content for word in rule['contains'])
        checks.append({'requirement':rule,'passed':ok})
    remaining=receipt.get('remaining_tasks',[])
    if not isinstance(remaining,list) or any(not isinstance(x,str) for x in remaining):remaining=['执行器未给出有效的剩余任务清单']
    return {'file_checks_passed':bool(artifacts) and all(c['passed'] for c in checks),'checks':checks,'executor_completed':receipt.get('completed') is True,'task_incomplete':receipt.get('status')=='partial' or bool(remaining),'remaining_tasks':remaining[:20],'limitations':limitations[:2000],'semantic_verification':'执行器自检；尚非独立语义判定'}

def verification_text(receipt):
    value=receipt.get('verification')
    if isinstance(value,str):return value.strip()
    if isinstance(value,(dict,list)) and value:
        text=json.dumps(value,ensure_ascii=False)
        if len(text)<=8000:return text
    return ''

def validate_details(store,scope,parent_id,input_ids,rules):
    input_items(store,scope,input_ids)
    if parent_id:
        parent=store.get(parent_id,scope)
        if parent['state'] not in TERMINAL:raise ValueError('先等待上一任务结束或取消，再提交续改')
        input_ids=list(dict.fromkeys(context(store,parent_id).get('input_ids',[])+input_ids))
        input_items(store,scope,input_ids)
    if not isinstance(rules,list) or len(rules)>10:raise ValueError('验收规则最多10项')
    for rule in rules:
        if not isinstance(rule,dict) or set(rule)-{'file','contains'} or not isinstance(rule.get('file'),str) or not 1<=len(rule['file'])<=160 or Path(rule['file']).name!=rule['file'] or '\\' in rule['file']:raise ValueError('验收只支持1至160字的文件名和必须包含的文本')
        terms=rule.get('contains',[])
        if not isinstance(terms,list) or len(terms)>20 or any(not isinstance(t,str) or len(t)>500 for t in terms):raise ValueError('验收文本无效')
    if len(json.dumps(rules,ensure_ascii=False))>8000:raise ValueError('验收规则总计最多8000字')
    return {'parent_id':parent_id,'input_ids':input_ids,'acceptance':rules}
