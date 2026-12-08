"""Transport-independent explicit task directives; no model or executor imports."""
import re

def directive(text):
    match=re.match(r'^\s*(新任务|独立任务)[：:]\s*(.+)',text,re.S)
    if match:return {'mode':'fresh','parent_id':'','text':match[2]}
    match=re.match(r'^\s*(续办|重试|重做)\s+([a-f0-9]{16})(?:[：:\s]+([\s\S]+))?$',text)
    if match:return {'mode':{'续办':'followup','重试':'retry','重做':'redo'}[match[1]],'parent_id':match[2],'text':match[3] or ''}
    return {'mode':'auto','parent_id':'','text':text}

def resolve_directive(store,scope,text,parent_id=''):
    value=directive(text)
    if value['mode']=='fresh' and parent_id:raise ValueError('新任务不能同时指定父任务')
    if value['parent_id']:
        if parent_id and parent_id!=value['parent_id']:raise ValueError('两个续办对象不一致')
        previous=store.get(value['parent_id'],scope)
        if value['mode']=='retry':
            if previous['state'] not in ('queued','running','completed'):raise ValueError('此前执行可能已有副作用，不自动重试；确认重新执行时请使用“重做 编号”')
            return value,previous
        if value['mode']=='followup' and not value['text']:raise ValueError('请说一下这次要修改什么')
    return value,None
