"""Validate every call before any dispatch; preserve explicitly quoted user text."""
import re
from .validation import InvalidOutput,json_object

TEXT_OPERATIONS={'bluefish_speak','bluefish_qzone_interact','bluefish_qzone_draft'}

def literal_text(request):
    markers=list(re.finditer(r'(?:原文(?:是)?|逐字发送)[：:]',request))
    if not markers:return None
    if len(markers)>1:raise InvalidOutput('ambiguous_literal_text')
    text=request[markers[0].end():]
    if len(text)>=2 and (text[0],text[-1]) in [('“','”'),('"','"'),('「','」')]:text=text[1:-1]
    if not text:raise InvalidOutput('missing_literal_text')
    return text

def protect_text(operation,arguments,request):
    if operation not in TEXT_OPERATIONS or 'text' not in arguments:return
    expected=literal_text(request)
    if expected is not None and arguments['text']!=expected:raise InvalidOutput('literal_text_changed')

def validate_plan(raw,catalogue,request,validate_arguments):
    plan=json_object(raw)
    if set(plan)!={'decision','calls'} or plan['decision'] not in ('execute','clarify','deny') or not isinstance(plan['calls'],list) or len(plan['calls'])>3:raise InvalidOutput('invalid_plan_shape')
    if (plan['decision']=='execute') != bool(plan['calls']):raise InvalidOutput('invalid_execution_decision')
    lookup={tool['name']:tool for tool in catalogue}
    for call in plan['calls']:
        if not isinstance(call,dict) or set(call)!={'operation','arguments'} or not isinstance(call['operation'],str) or not isinstance(call['arguments'],dict):raise InvalidOutput('invalid_call_shape')
        if call['operation'] not in lookup:raise InvalidOutput('unknown_operation')
        if set(call['arguments']) & {'stream_id','session_id','user_id','platform'}:raise InvalidOutput('identity_override')
        try:validate_arguments(call['arguments'],lookup[call['operation']]['parameters'])
        except (ValueError,TypeError) as exc:raise InvalidOutput('invalid_arguments') from exc
        protect_text(call['operation'],call['arguments'],request)
    return plan

async def current_request(ctx,scope,self_id,now=None):
    """Fetch a fresh human request from Host; identity is never supplied by the model."""
    import time
    from datetime import datetime
    now=time.time() if now is None else now
    from .host import recent_messages
    try:messages=await recent_messages(ctx,scope,limit=12,hours=1)
    except Exception:raise InvalidOutput('request_context_unavailable') from None
    candidates=[]
    for message in messages if isinstance(messages,list) else []:
        if not isinstance(message,dict) or message.get('is_bot') or message.get('is_notify'):continue
        supplied=str(message.get('session_id') or message.get('stream_id') or scope)
        if supplied!=scope:continue
        user=(message.get('message_info') or {}).get('user_info') or {}
        uid=str(user.get('user_id') or message.get('user_id') or '')
        if not uid or uid==str(self_id):continue
        stamp=message.get('timestamp') or 0
        try:stamp=float(stamp)
        except (TypeError,ValueError):
            try:stamp=datetime.fromisoformat(str(stamp)).timestamp()
            except ValueError:continue
        if not -5<=now-stamp<=180:continue
        candidates.append({'stamp':stamp,'text':str(message.get('processed_plain_text') or ''),'message_id':str(message.get('message_id') or message.get('id') or '')})
    if not candidates:raise InvalidOutput('request_context_unavailable')
    return max(candidates,key=lambda item:item['stamp'])

async def protect_current_request(ctx,scope,operation,arguments,self_id,now=None):
    """Called at the provider boundary, including direct provider tools."""
    if operation not in TEXT_OPERATIONS or not arguments.get('text'):return False
    request=(await current_request(ctx,scope,self_id,now))['text']
    protect_text(operation,arguments,request)
    return literal_text(request) is not None

async def protect_local_request(ctx,scope,operation,arguments,config_path):
    if operation not in TEXT_OPERATIONS or not arguments.get('text'):return False
    import tomllib
    from pathlib import Path
    self_id=tomllib.loads(Path(config_path).read_text('utf-8'))['bot']['qq_account']
    return await protect_current_request(ctx,scope,operation,arguments,str(self_id))
