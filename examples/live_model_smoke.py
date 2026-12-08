"""Opt-in real model smoke test on synthetic evidence. No QQ messages or private records."""
from pathlib import Path
import argparse,asyncio,json,os,time
from bluefish_agent.workflows import game_review
from bluefish_agent.telemetry import Tracer

async def run(base_url,key,model,directory):
    import requests
    usage={};saved=[]
    tracer=Tracer(Path(directory)/'traces.jsonl')
    async def retrieve(scope,query):return {'success':True,'synthetic':True,'records':[{'source':'synthetic:guess-007','text':'本次合成游戏结束：肥鱼赢7局，管理员赢2局。没有保存逐步猜测记录。'}]}
    async def summarize(query,records):
        def request():
            session=requests.Session();session.trust_env=False
            response=session.post(base_url.rstrip('/')+'/chat/completions',headers={'Authorization':'Bearer '+key},json={'model':model,'messages':[{'role':'system','content':'仅根据提供的合成记录写一段简短复盘。明确赢家和双方局数；没有过程则说明缺少过程，不补造。'},{'role':'user','content':json.dumps(records,ensure_ascii=False)}],'max_tokens':350,'stream':False},timeout=60)
            if response.status_code!=200:raise RuntimeError('Model HTTP '+str(response.status_code))
            data=response.json();usage.update(data.get('usage') or {});return data['choices'][0]['message']['content']
        return await asyncio.to_thread(request)
    async def remember(scope,identity,text):
        if not any(v in text for v in ('7','七')) or not any(v in text for v in ('2','二','两')):raise ValueError('Synthetic score not retained')
        path=Path(directory)/'memory-receipt.json';path.write_text(json.dumps({'task_id':identity,'synthetic':True,'text':text},ensure_ascii=False),'utf-8');saved.append(identity)
    engine=game_review(directory,retrieve,summarize,remember,tracer);identity=engine.create({'scope':'synthetic-owner','query':'复盘这场猜数字'})
    started=time.perf_counter()
    with tracer.span('live_model_smoke',task_id=identity) as span:
        result=await engine.run(identity)
        if 'prompt_tokens' in usage:span['input_tokens']=usage['prompt_tokens']
        if 'completion_tokens' in usage:span['output_tokens']=usage['completion_tokens']
    return {'task_id':identity,'state':result['task']['state'],'model':model,'synthetic_evidence':True,'real_qq_writes':0,'model_requests':1,'elapsed_seconds':round(time.perf_counter()-started,3),'usage':usage,'memory_write_verified':bool(saved)}

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--output-dir',default='artifacts/live-smoke');args=parser.parse_args()
    result=asyncio.run(run(os.environ['BLUEFISH_TEST_BASE_URL'],os.environ['BLUEFISH_TEST_API_KEY'],os.environ['BLUEFISH_TEST_MODEL'],args.output_dir))
    path=Path(args.output_dir)/'report.json';path.write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf-8');print(json.dumps(result,ensure_ascii=False))
if __name__=='__main__':main()
