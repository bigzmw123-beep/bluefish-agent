"""Publish a finished, immutable session snapshot to the user's DSH history."""
from pathlib import Path
import hashlib,os,shutil,uuid

def publish(store,identity,scope,destination=None):
    from .assistant import confined,TERMINAL
    job=store.get(identity,scope)
    if job['state'] not in TERMINAL or not job['session_id']:raise ValueError('任务尚未结束或没有DSH会话，不能同步')
    source_root=store.directory/'dsh-home/sessions'
    matches=list(source_root.glob('*/'+job['session_id']))
    if len(matches)!=1:raise ValueError('未找到唯一DSH会话记录')
    source=confined(source_root,matches[0]);relative=source.relative_to(source_root.resolve())
    target_root=Path(destination or Path.home()/'.dsh/sessions').resolve();target_root.mkdir(parents=True,exist_ok=True)
    target=confined(target_root,target_root/relative)
    files={}
    for file in source.rglob('*'):
        if file.is_symlink() or (hasattr(file,'is_junction') and file.is_junction()):raise ValueError('会话中不允许链接')
        if file.is_file():
            raw=confined(source,file).read_bytes()
            if len(raw)>64*1024*1024:raise ValueError('会话文件过大')
            files[str(file.relative_to(source))]=hashlib.sha256(raw).hexdigest()
    if not files:raise ValueError('会话记录为空')
    if target.exists():
        for name,digest in files.items():
            file=confined(target,target/name)
            if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest()!=digest:raise ValueError('DSH历史已有不同内容，不覆盖你的后续对话')
        return {'synced':True,'already_present':True,'session_id':job['session_id']}
    target.parent.mkdir(parents=True,exist_ok=True)
    temporary=confined(target_root,target.parent/('.bluefish-'+uuid.uuid4().hex))
    shutil.copytree(source,temporary)
    temporary.rename(target)
    return {'synced':True,'already_present':False,'session_id':job['session_id'],'note':'在DSH历史中查找此会话；若列表未刷新，请重新打开DSH。不要同时从两端继续同一任务。'}
