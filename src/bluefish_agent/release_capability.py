"""Delivery application API, independent of QQ, DSH and GitHub credentials."""
import re,time

CAPABILITY={'software':'delivery','name':'bluefish_repository_release','description':'当前授权仓库的交付服务。先snapshot生成可核对快照，再按明确指令commit、push、pr、publish（提交并推送创建PR）、merge（校验固定SHA及CI）、apply（本地写回）、sync（同步PR合并提交）。status查询，checks查看CI；publish的auto_merge仅在用户明确要求时启用。执行器不得自行调用。','endpoint':'bluefish.provider.release','method':'release',
 'parameters':{'type':'object','properties':{'action':{'type':'string','enum':['snapshot','status','checks','commit','push','pr','publish','merge','apply','sync','stop_auto','retry_authorize']},'project_id':{'type':'string'},'release_id':{'type':'string','pattern':'^[a-f0-9]{32}$'},'title':{'type':'string','minLength':1,'maxLength':200},'body':{'type':'string','maxLength':6000},'base_branch':{'type':'string','maxLength':200},'auto_merge':{'type':'boolean'},'allow_no_checks':{'type':'boolean'},'retry_action':{'type':'string','enum':['commit','push','pr','merge','apply','sync']},'confirmed_not_applied':{'type':'boolean'}},'required':['action'],'additionalProperties':False}}

def intent(text):
    if '停止自动合并' in text:return 'stop_auto'
    if re.search(r'不要|禁止|暂不|别',text):return ''
    for action,pattern in [('publish',r'发布交付|发布代码|提交PR|创建PR|自动合并交付'),('merge',r'合并交付|合并PR|合并这个PR'),('apply',r'写回交付|写回源目录'),('sync',r'同步交付|同步主分支'),('commit',r'提交交付|提交代码'),('push',r'推送交付|推送代码'),('snapshot',r'交付快照|准备发布')]:
        if re.search(pattern,text,re.I):return action
    return ''

def execute(service,scope,project,args):
    action=args['action'];identity=args.get('release_id','')
    if action=='snapshot':return {'success':True,'release':service.snapshot(scope,project,args.get('title','BlueFish project update'),args.get('body',''),args.get('base_branch',''),args.get('allow_no_checks',False))}
    if action=='status':return {'success':True,**({'release':service.get(scope,project,identity)} if identity else {'releases':service.list(scope,project)})}
    if not identity:raise ValueError('请先生成并核对交付快照，提供release_id')
    if action=='checks':
        s=service.get(scope,project,identity);p=s['payload']
        if not p['repository']:raise ValueError('该交付没有GitHub远程')
        value=service.github.checks(p['repository'],service.committed(s))
    elif action=='publish':service.publish(scope,project,identity,args.get('auto_merge',False));value={'published':True,'auto_merge':args.get('auto_merge',False)}
    elif action=='stop_auto':
        service.get(scope,project,identity)
        with service.store.db() as db:db.execute("UPDATE release_snapshots SET auto_state='stopped',updated=? WHERE id=?",(time.time(),identity))
        value={'stopped':True}
    elif action=='retry_authorize':value=service.authorize_retry(scope,project,identity,args.get('retry_action',''),args.get('confirmed_not_applied',False))
    else:
        method={'commit':service.commit,'push':service.push,'pr':service.pull_request,'merge':service.merge,'apply':service.apply_local,'sync':service.sync_local}.get(action)
        if method is None:raise ValueError('未知交付动作')
        value=method(scope,project,identity)
    return {'success':True,'release':service.get(scope,project,identity),'result':value}
