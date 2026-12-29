"""Executor checkpoint contract, independent of channels and communication tools."""
import hashlib
import json
from pathlib import Path
import re
from .path_utils import native_path

CONTRACT='''\n若必须补齐外部材料才能继续，不要编造或联系同事。保存当前代码和进度，在 outputs/result.json 写：
{"status":"needs_materials","completed":false,"summary":"已完成步骤","material_request":{"description":"具体材料、产品和版本","must_include":["必含内容"],"resume_at":"补齐后从哪里继续"}}。
之后正常结束本次执行，释放执行器。恢复时核对已有文件，不重复已完成操作。'''


def material_need(receipt):
    if receipt.get('status')!='needs_materials':return None
    need=receipt.get('material_request')
    if receipt.get('completed') is not False or not isinstance(need,dict):raise ValueError('补料回执格式无效')
    for field in ('description','resume_at'):
        if not isinstance(need.get(field),str) or not 1<=len(need[field].strip())<=1600:raise ValueError('补料缺少具体描述或恢复位置')
    terms=need.get('must_include',[])
    if not isinstance(terms,list) or len(terms)>20 or any(not isinstance(t,str) or not 1<=len(t)<=300 for t in terms):raise ValueError('补料内容无效')
    if not isinstance(receipt.get('summary'),str) or not receipt['summary'].strip():raise ValueError('补料缺少进度')
    return {'description':need['description'],'must_include':terms,'resume_at':need['resume_at'],'progress':receipt['summary'][:3000]}


def checkpoint(store,job,workspace,need,secrets=()):
    from .assistant import confined
    files=[];size=0;destination=store.directory/'checkpoints'/job['id']
    for path in sorted(Path(workspace).rglob('*')):
        if path.is_symlink():raise ValueError('恢复快照不接受符号链接')
        if not path.is_file():continue
        path=confined(workspace,path);relative=path.relative_to(Path(workspace).resolve())
        if any(part.startswith('.') or part in ('inputs','previous_outputs','node_modules','__pycache__') for part in relative.parts):continue
        if path.name in ('task.txt','stderr.log','result.json','previous_task.md'):continue
        if re.search(r'(?i)credential|password|cookie|secret|api.?key|token|密钥|密码',path.name):raise ValueError('恢复快照中存在敏感命名文件')
        if path.stat().st_size>20*1024*1024-size:raise ValueError('恢复快照超出20MB限制')
        raw=path.read_bytes();size+=len(raw)
        if len(files)>=100 or size>20*1024*1024:raise ValueError('恢复快照超出100文件或20MB限制')
        if any(secret and secret.encode() in raw for secret in secrets):raise ValueError('恢复快照包含密钥')
        target=native_path(confined(destination,destination/relative));target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
        files.append({'path':relative.as_posix(),'sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)})
    with store.db() as db:
        db.execute('CREATE TABLE IF NOT EXISTS execution_checkpoints(job TEXT PRIMARY KEY,data TEXT)')
        db.execute('INSERT OR REPLACE INTO execution_checkpoints VALUES(?,?)',(job['id'],json.dumps({'need':need,'files':files},ensure_ascii=False)))


def get_checkpoint(store,job):
    with store.db() as db:
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='execution_checkpoints'").fetchone()
        row=db.execute('SELECT data FROM execution_checkpoints WHERE job=?',(job,)).fetchone() if exists else None
    return json.loads(row[0]) if row else None


def restore(store,parent,workspace):
    from .assistant import confined
    saved=get_checkpoint(store,parent)
    if not saved:return False
    directory=store.directory/'checkpoints'/parent
    for item in saved['files']:
        source=confined(directory,directory/item['path']);raw=native_path(source).read_bytes()
        if len(raw)!=item['bytes'] or hashlib.sha256(raw).hexdigest()!=item['sha256']:raise ValueError('恢复文件校验失败')
        target=native_path(confined(workspace,Path(workspace)/item['path']));target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes(raw)
    (Path(workspace)/'resume_progress.json').write_text(json.dumps(saved['need'],ensure_ascii=False),encoding='utf-8')
    return True
