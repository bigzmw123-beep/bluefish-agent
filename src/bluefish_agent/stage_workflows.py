"""Versioned stage templates using the existing durable goal supervisor."""
import json
from .computer_workflows import CONTRACTS

class StageWorkflows:
    def __init__(self,goals):self.goals=goals
    def create(self,scope,objective,conversation='',stages='research,design,implementation',request_key='',max_tasks=6,window_seconds=3600,due=0):
        kinds=stages.split(',')
        if not kinds or len(kinds)>3 or len(set(kinds))!=len(kinds) or any(k not in CONTRACTS for k in kinds):raise ValueError('阶段只能从research、design、implementation中各选一次')
        if sorted(kinds,key=lambda k:['research','design','implementation'].index(k))!=kinds:raise ValueError('阶段顺序应为调研、设计、实现')
        if not isinstance(objective,str) or not 1<=len(objective)<=1800 or max_tasks<len(kinds):raise ValueError('阶段目标1至1800字，任务预算不能小于阶段数')
        steps=[]
        markers={'research':'调研','design':'详细设计','implementation':'项目推进'}
        for i,kind in enumerate(kinds):
            c=CONTRACTS[kind]
            steps.append({'title':c['name'],'task':'【'+markers[kind]+'工作流】本轮只完成'+c['name']+'阶段，不替代后续阶段。项目目标：'+objective+('。读取已完成的前置阶段文件，保持需求与决策可追溯。' if i else ''),'depends':[i-1] if i else [],'acceptance':[{'file':name,'contains':[]} for name in c['files']],'review':kind=='implementation'})
            if kind!='implementation':steps[-1]['task']+='。禁止编写或修改代码，不提前实现。'
        goal=self.goals.create(scope,objective,conversation,max_tasks,window_seconds,due,request_key)
        return self.goals.install_plan(scope,goal['id'],{'question':'','steps':steps})
    def repair(self,scope,identity,position,task,plan_hash):
        g=self.goals.get(scope,identity);steps=[s for s in g['steps'] if s['revision']==g['revision']]
        original=next((s for s in steps if s['position']==position),None)
        if not original:raise ValueError('阶段不存在')
        if task:
            prefix=original['data']['task'].split('】',1)[0]+'】'
            task=prefix+'修复本阶段：'+task
        return self.goals.repair_step(scope,identity,position,task,plan_hash)
