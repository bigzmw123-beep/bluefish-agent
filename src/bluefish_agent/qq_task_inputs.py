"""Collect a recent owner-sent QQ file using trusted adapter metadata only."""
from pathlib import Path
import os,time
from .task_context import save_input,MAX_INPUT

async def collect(ctx,store,scope,owner,root,request_key=''):
    async def call(action,params):
        value=await ctx.api.call('adapter.napcat.action.call',action_name=action,params=params)
        if not isinstance(value,dict) or value.get('status')!='ok':raise ValueError('QQ文件接口未确认成功')
        return value.get('data') or {}
    anchor=time.time()
    if request_key and request_key.lstrip('-').isdigit():
        command=await call('get_msg',{'message_id':request_key})
        if str((command.get('sender') or {}).get('user_id'))!=str(owner):raise ValueError('原始附件任务消息不属于管理员')
        anchor=float(command.get('time') or 0)
        if not -5<=time.time()-anchor<=1800:raise ValueError('原始任务已超过30分钟，请重新交办附件任务')
    history=await call('get_friend_msg_history',{'user_id':owner,'count':20})
    candidates=[]
    for message in history.get('messages',[]):
        if str((message.get('sender') or {}).get('user_id') or message.get('user_id'))!=str(owner):continue
        stamp=float(message.get('time') or 0)
        if not -5<=anchor-stamp<=300:continue
        for segment in message.get('message',[]) if isinstance(message.get('message'),list) else []:
            if segment.get('type')=='file' and (segment.get('data') or {}).get('file_id'):candidates.append((stamp,segment['data']))
    if not candidates:raise ValueError('未找到五分钟内由管理员发送的文件。请先在本私聊发文件，再发送 /附件任务 要求')
    meta=max(candidates,key=lambda pair:pair[0])[1]
    detail=await call('get_file',{'file_id':str(meta['file_id'])})
    source=Path(str(detail.get('file') or '')).resolve()
    roots=[Path(root)/'NapCat',Path.home()/'Documents/Tencent Files/NapCat',Path(os.environ.get('LOCALAPPDATA',str(Path.home()/'AppData/Local')))/'Temp',Path(os.environ.get('APPDATA',str(Path.home()/'AppData/Roaming')))/'Tencent']
    if not any(source.is_relative_to(r.resolve()) for r in roots) or not source.is_file():raise ValueError('QQ附件缓存不在已授权目录，请检查本机NapCat缓存路径')
    if source.stat().st_size>MAX_INPUT:raise ValueError('QQ附件超过10MB')
    return save_input(store,scope,str(detail.get('file_name') or meta.get('name') or source.name),source.read_bytes())
