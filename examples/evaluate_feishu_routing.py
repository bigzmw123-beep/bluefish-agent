"""Frozen synthetic routing evaluation. Never sends messages or executes tasks."""
from concurrent.futures import ThreadPoolExecutor
import json
import hashlib
from datetime import datetime,timezone
from pathlib import Path
import time
import tomllib
from bluefish_agent.agent_core.model import json_decision
from bluefish_agent.business.feishu.message_classifier import MessageClassifier,PROMPT,ACTIONS


def candidates(scenario):
    doc={'task_id':'a'*32,'goal':'查找云小栈说明文档','state':'searching','relation':'requester'}
    report={'task_id':'b'*32,'goal':'整理评审报告','state':'searching','relation':'requester'}
    if scenario=='none':return []
    if scenario in ('waiting','two_waiting','helper'):doc={**doc,'state':'waiting'}
    if scenario=='helper':doc={**doc,'relation':'waiting_contact'}
    if scenario=='completed':doc={**doc,'state':'completed'}
    if scenario=='two_waiting':report={**report,'state':'waiting'}
    return [doc,report] if scenario in ('two','two_waiting') else [doc]


def main():
    root=Path(__file__).resolve().parents[1]
    config=tomllib.loads(Path('D:/QQ-AI/BlueFish/config/model_config.toml').read_text(encoding='utf-8'))
    provider=next(p for p in config['api_providers'] if p['name']=='DeepSeek')
    model=next(m['model_identifier'] for m in config['models'] if m.get('api_provider')=='DeepSeek' and 'flash' in m.get('name',''))
    cases=json.loads((root/'fixtures/feishu-message-routing-40.json').read_text(encoding='utf-8'))
    def evaluate(case):
        used=[];started=time.monotonic()
        def classify(packet):
            used.append(True)
            return json_decision(provider,model,PROMPT,packet,ACTIONS)
        try:
            actual=MessageClassifier(classify).classify(case['text'],candidates(case['scenario']),{'recent':[],'summary':''},case['explicit'] or None)
            passed=actual['action']==case['expected_action'] and (not case['expected_target'] or actual.get('task_id')==case['expected_target'])
            return {'id':case['id'],'passed':passed,'actual':actual,'model_used':bool(used),'seconds':round(time.monotonic()-started,3)}
        except Exception as exc:return {'id':case['id'],'passed':False,'error':type(exc).__name__,'model_used':bool(used)}
    started=time.monotonic()
    with ThreadPoolExecutor(max_workers=3) as pool:results=list(pool.map(evaluate,cases))
    report={'model':model,'run_at':datetime.now(timezone.utc).isoformat(),'prompt_sha256':hashlib.sha256(PROMPT.encode()).hexdigest(),
            'model_calls':sum(r['model_used'] for r in results),'parallelism':3,
            'samples':len(cases),'passed':sum(r['passed'] for r in results),'seconds':round(time.monotonic()-started,2),
            'scope':'冻结合成样本，仅分流；不代表真实收发、全量用户泛化或执行成功率','results':results}
    path=root/'artifacts/feishu-routing-40.json';path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in report.items() if k!='results'},ensure_ascii=True))
    print('failed_cases',[r['id'] for r in results if not r['passed']])


if __name__=='__main__':main()
