"""Expose existing scoped memory tools to the Desktop MCP channel."""
FIELDS={
    'bluefish_memory_search':('search',{'query'}),
    'bluefish_self_memory':('self_memory',{'kind','day','query'}),
    'bluefish_memory_remember':('remember',{'text'}),
    'bluefish_recall_details':('recall_details',{'source','query','session','day','limit'}),
    'bluefish_grounded_recall':('grounded_recall',{'query','source'}),
}
async def dispatch(plugin,operation,arguments,stream_id):
    if not stream_id or stream_id!=await plugin.owner_scope():return {'success':False,'error':'记忆通道仅管理员私聊可用'}
    if operation not in FIELDS or not isinstance(arguments,dict):return {'success':False,'error':'不支持的记忆能力'}
    method,fields=FIELDS[operation]
    if set(arguments)-fields:raise ValueError('不支持的记忆参数或身份覆盖')
    for key,value in arguments.items():
        if key=='limit':
            if type(value) is not int or not 1<=value<=12:raise ValueError('limit须为1至12')
        elif not isinstance(value,str) or len(value)>6000:raise ValueError('记忆参数须为有界文本')
    result=await getattr(plugin,method)(stream_id=stream_id,**arguments)
    return result
