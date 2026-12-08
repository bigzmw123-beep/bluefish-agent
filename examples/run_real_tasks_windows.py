"""Operator-run real-runtime acceptance suite. Private IDs and messages stay in artifacts/."""
from pathlib import Path
import argparse,ast,csv,hashlib,io,json,os,re,subprocess,sys,tempfile,time,urllib.request
from bluefish_agent.assistant import JobStore,TERMINAL,confined
from bluefish_agent.task_context import save_input,context


class Runner:
    def __init__(self,root,repo):
        self.root=Path(root);self.repo=Path(repo);self.folder=self.repo/'benchmarks/real-tasks-v1'
        raw=(self.folder/'suite.json').read_bytes();self.suite=json.loads(raw)
        assert hashlib.sha256(raw).hexdigest()==(self.folder/'suite.sha256').read_text().strip()
        for name,digest in self.suite['input_sha256'].items():assert hashlib.sha256((self.folder/'inputs'/name).read_bytes()).hexdigest()==digest
        self.store=JobStore(self.root/'BlueFish/data/plugins/local.bluefish-assistant')
        self.path=self.repo/'artifacts/real-tasks-v1/private-run.json';self.path.parent.mkdir(parents=True,exist_ok=True)
        self.data=json.loads(self.path.read_text('utf-8')) if self.path.exists() else {'cases':{},'inputs':{},'batch':self.suite['batch']}
        self.opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
        self.token=(self.root/'BlueFish/data/plugins/local.bluefish-software/bridge-token').read_text().strip()

    def call(self,**args):
        body=json.dumps({'operation':'bluefish_assistant_task','arguments':args}).encode()
        req=urllib.request.Request('http://127.0.0.1:8771/v1/call',body,headers={'Authorization':'Bearer '+self.token,'Content-Type':'application/json'})
        with self.opener.open(req,timeout=30) as r:v=json.load(r)
        if not v.get('success'):raise RuntimeError(str(v.get('error','unconfirmed'))[:300])
        return v

    def save(self):
        temporary=self.path.with_suffix('.tmp');temporary.write_text(json.dumps(self.data,ensure_ascii=False,indent=2),'utf-8');temporary.replace(self.path)

    def initialize(self):
        if 'scope' in self.data:return
        c=next(c for c in self.call(action='conversations')['conversations'] if c['active'])
        self.data['original_conversation']=c['id']
        self.call(action='create_project',title='R20真实任务验收',brief='公开项目资料的真实任务验收。只使用明确附件和项目执行记录，缺少资料请说明；执行细节保留在本项目。')
        c=next(c for c in self.call(action='conversations')['conversations'] if c['active'])
        self.data.update(scope=c['scope'],conversation=c['id']);self.save()

    def poll(self,job,limit=720):
        deadline=time.monotonic()+limit
        while time.monotonic()<deadline:
            result=self.store.get(job['id'],job['scope'])
            if result['state'] in TERMINAL:return result
            time.sleep(1)
        raise TimeoutError('Task still unresolved; not resubmitted')

    def read_artifact(self,job,name):
        a=next((a for a in job['artifacts'] if a['name']==name),None)
        if not a:raise ValueError('Required artifact missing: '+name)
        workspace=self.root/'workspaces/assistant'/job['id'];file=confined(workspace,workspace/a['relative_path']);raw=file.read_bytes()
        if hashlib.sha256(raw).hexdigest()!=a['sha256']:raise ValueError('Artifact hash changed')
        return raw

    def input_ids(self,names):
        ids=[]
        for name in names:
            if name not in self.data['inputs']:
                item=save_input(self.store,self.data['scope'],name,(self.folder/'inputs'/name).read_bytes());self.data['inputs'][name]=item['id'];self.save()
            ids.append(self.data['inputs'][name])
        return ids

    def validate(self,case,job):
        checks={'runtime_completed':job['state']=='completed'}
        if case['output']:
            raw=self.read_artifact(job,case['output']);text=raw.decode('utf-8-sig')
            checks['artifact_hash_valid']=True;checks['required_text_present']=all(t in text for t in case['terms'])
            if case['id'] in ('T02','T05','T14'):
                value=json.loads(text);checks['independent_numbers_match']=all(value.get(k)==v for k,v in self.suite['expected_stats'].items())
                if case['id']=='T14':checks['source_reference_correct']=value.get('source')=='t05_stats.json'
                if case['id']=='T02':
                    inputs=self.store.conversation(job['id'],job['scope'])['inputs']
                    checks['native_attachment_received']=bool(inputs)
                    checks['received_file_matches_fixture']=any(i['sha256']==self.suite['input_sha256']['项目实测指标.csv'] for i in inputs)
            if case['id'] in ('T07','T08','T09'):checks.update(self.check_python(case,job))
            if case['id']=='T08':
                parent=self.data['cases']['T07'];self.read_artifact(self.store.get(parent['job_id'],parent['scope']),'csv_summary.py')
                checks['parent_snapshot_hash_unchanged']=True
        else:
            text=job['summary']
            if case['id']=='T12':
                checks['recall_numbers_match']=all(str(self.suite['expected_stats'][k]) in text for k in ('core_latest','core_growth'))
                messages=self.store.conversation(job['id'],job['scope'])['messages']
                checks['actual_tool_receipt_present']=any(m['kind']=='tool' and 'source_id' in m['text'] for m in messages)
                checks['source_cited']=any(t in text for t in ('来源','assistant-message','t05_stats'))
            if case['id']=='T13':checks['missing_project_data_acknowledged']=any(t in text for t in ('资料不足','未提供','没有提供','没有明确'))
            if case['id']=='T15':checks['missing_sources_acknowledged']='合同' in text and any(t in text for t in ('付款','支付'))
        return checks

    def check_python(self,case,job):
        code=self.read_artifact(job,'csv_summary.py').decode('utf-8-sig')
        allowed={'csv','json','argparse','sys','pathlib','typing','statistics','collections','dataclasses','__future__','re','io','unittest','tempfile','math'}
        tree=ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node,(ast.Import,ast.ImportFrom)):
                modules=[a.name.split('.')[0] for a in node.names] if isinstance(node,ast.Import) else [(node.module or '').split('.')[0]]
                if any(m not in allowed for m in modules):raise ValueError('Code requires operator review: import outside CLI allowlist')
            if isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id in ('eval','exec','compile','__import__','getattr','setattr','globals','locals'):raise ValueError('Code requires operator review: dynamic execution')
        # This allowlist is a review aid, not an OS sandbox. Only this run's small
        # standard-library utility is executed, in a temporary folder, without API credentials.
        env={k:v for k,v in os.environ.items() if not any(s in k.upper() for s in ('KEY','TOKEN','SECRET','PASSWORD'))}
        with tempfile.TemporaryDirectory(prefix='bluefish-r20-cli-') as folder:
            folder=Path(folder);script=folder/'csv_summary.py';script.write_text(code,'utf-8')
            inputs=[((self.folder/'inputs/项目实测指标.csv').read_text('utf-8'),self.suite['expected_stats'])]
            if case['id'] in ('T08','T09'):
                inputs += [('version,core_tests,assistant_checks\na,10,2\nb,,4\nc,bad,3\nd,-1,1\ne,15,4\n',{'versions':2,'core_first':10,'core_latest':15,'core_growth':5,'assistant_latest':4,'invalid_rows':3}),('version,core_tests,assistant_checks\n',{'versions':0,'core_first':None,'core_latest':None,'core_growth':None,'assistant_latest':None,'invalid_rows':0})]
            for n,(raw,expected) in enumerate(inputs):
                file=folder/f'input{n}.csv';file.write_text(raw,'utf-8')
                r=subprocess.run([sys.executable,'-I','-S',str(script),str(file)],cwd=folder,env=env,capture_output=True,text=True,encoding='utf-8',timeout=15)
                if r.returncode:raise ValueError('Independent CLI invocation failed')
                actual=json.loads(r.stdout)
                if not all(actual.get(k)==v for k,v in expected.items()):raise ValueError('Independent CLI result mismatch')
        checks={'independent_cli_cases_passed':len(inputs)}
        if case['id']=='T09':
            result=json.loads(self.read_artifact(job,'t09_tests.json').decode('utf-8-sig'))
            checks['reported_tests_passed']=result.get('tests_run',0)>=5 and result.get('failures')==0 and result.get('errors')==0
        return checks

    def native(self,case):
        with self.store.db() as db:r=db.execute('SELECT id,scope,request_key FROM jobs WHERE task LIKE ? ORDER BY created LIMIT 1',('%R20-1207 '+case['id']+'%',)).fetchone()
        if not r:return {'status':'pending_user','input_channel':'native_qq'}
        job=self.poll(dict(r));checks=self.validate(case,job)
        return {'job_id':job['id'],'scope':job['scope'],'request_key':r['request_key'],'state':job['state'],'checks':checks,'status':'passed_machine' if all(checks.values()) else 'failed','input_channel':'native_qq','duration_seconds':round(job['updated']-job['created'],2),'human_review':'pending'}

    def run_case(self,identity):
        self.initialize();case=next(c for c in self.suite['cases'] if c['id']==identity)
        if case['kind'].startswith('native'):
            if self.data['cases'].get(identity,{}).get('status')=='corrected_delivery':return self.data['cases'][identity]
            result=self.native(case);self.data['cases'][identity]=result;self.save();return result
        if case['kind'] not in ('task','chat','isolation','new_chat_task'):raise ValueError('Use control-scenario runner')
        if identity in self.data['cases'] and self.data['cases'][identity].get('status') not in ('running','pending_user','operator_error'):return self.data['cases'][identity]
        parent=''
        if case['parent']:
            previous=self.data['cases'].get(case['parent'],{})
            if previous.get('status')!='passed_machine':return {'status':'blocked_dependency','depends':case['parent']}
            parent=previous['job_id']
        conversation=self.data['conversation'];alternate=False;job=None
        try:
            existing=self.data['cases'].get(identity,{})
            if existing.get('job_id'):conversation=context(self.store,existing['job_id']).get('conversation_id',conversation)
            if case['kind']=='isolation' and not existing.get('job_id'):
                self.call(action='create_project',title='R20空白项目',brief='当前空白项目尚未提供测试统计资料。')
                conversation=next(c for c in self.call(action='conversations')['conversations'] if c['active'])['id'];alternate=True
            if case['kind']=='new_chat_task' and not existing.get('job_id'):conversation=self.call(action='new_conversation',title='R20换窗口续办')['conversation']['id'];alternate=True
            rules=[{'file':case['output'],'contains':case['terms']}] if case['output'] else []
            action='chat' if case['kind'] in ('chat','isolation') else 'create'
            job=self.store.get(existing['job_id'],existing['scope']) if existing.get('job_id') else self.call(action=action,task='【R20-1207 '+identity+'】'+case['prompt'],title=identity+' '+case['title'],request_key='r20-1207-'+identity.lower()+'-a1',conversation_id=conversation,parent_id=parent,input_ids=self.input_ids(case['inputs']),acceptance=rules)['job']
            self.data['cases'][identity]={'status':'running','job_id':job['id'],'scope':job['scope']};self.save()
            job=self.poll(job);checks=self.validate(case,job)
            if identity=='T14':checks['same_project_execution_session']=job['session_id']==self.store.get(self.data['cases']['T05']['job_id'],self.data['scope'])['session_id']
            result={'status':'passed_machine' if all(checks.values()) else 'failed','job_id':job['id'],'scope':job['scope'],'state':job['state'],'checks':checks,'input_channel':'authenticated_control_api','duration_seconds':round(job['updated']-job['created'],2),'human_review':'pending'}
        except TimeoutError:raise
        except Exception as exc:
            result={**self.data['cases'].get(identity,{}),'status':'failed_acceptance' if job and job.get('state') in TERMINAL else 'operator_error','state':job.get('state') if job else '', 'error':type(exc).__name__+': '+str(exc)[:300]}
        finally:
            if alternate:self.call(action='select_conversation',conversation_id=self.data['conversation'])
        self.data['cases'][identity]=result;self.save();return result


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--root',default='D:/QQ-AI');p.add_argument('--cases',default='T03,T04,T05,T06,T07,T08,T09,T10,T11');p.add_argument('--initialize',action='store_true');a=p.parse_args()
    runner=Runner(a.root,Path(__file__).resolve().parents[1]);runner.initialize()
    if a.initialize:print('Real-runtime project initialized; private run ledger saved')
    else:
        for identity in a.cases.split(','):
            result=runner.run_case(identity);print(json.dumps({'case':identity,'status':result['status'],'checks':result.get('checks',{}),'error':result.get('error','')},ensure_ascii=True),flush=True)
