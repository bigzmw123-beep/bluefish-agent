"""No network/account/model. Demonstrates a complete, durable game-review workflow."""
from pathlib import Path
import argparse,asyncio,hashlib,json,os
from .tasks import Engine,Step
from .telemetry import Tracer

def workflow(directory):
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    async def retrieve(ctx):
        return {'source':'synthetic:holdem-001','facts':['第三手管理员加注，肥鱼弃牌。','最终肥鱼赢2手，管理员赢1手。'],'synthetic':True}
    async def summarize(ctx):return {'text':'演示复盘：'+''.join(ctx['results']['retrieve']['facts']),'source':ctx['results']['retrieve']['source']}
    async def save(ctx):
        path=directory/(ctx['task_id']+'.txt');text=ctx['results']['summarize']['text']
        if path.exists() and path.read_text('utf-8')!=text:raise ValueError('Artifact conflict')
        tmp=path.with_suffix('.tmp');tmp.write_text(text,'utf-8');tmp.replace(path)
        return {'file':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    async def verify(ctx):
        receipt=ctx['results']['save'];path=Path(receipt['file'])
        if hashlib.sha256(path.read_bytes()).hexdigest()!=receipt['sha256']:raise ValueError('Receipt mismatch')
        return {'verified':True,'source':ctx['results']['retrieve']['source']}
    return Engine(directory/'tasks.sqlite3',[Step('retrieve'),Step('summarize'),Step('save',write=True),Step('verify')],
                  {'retrieve':retrieve,'summarize':summarize,'save':save,'verify':verify},Tracer(directory/'traces.jsonl'))
def main():
    parser=argparse.ArgumentParser();parser.add_argument('--data-dir',default=os.environ.get('BLUEFISH_DATA_DIR','./artifacts'));parser.add_argument('--task-id',default='demo-game-review');args=parser.parse_args()
    engine=workflow(args.data_dir);identity=engine.create({'request':'复盘最近一场游戏并保存','mode':'synthetic'},args.task_id)
    result=asyncio.run(engine.run(identity));print(json.dumps({'task_id':identity,'state':result['task']['state'],'steps':[{k:r[k] for k in ('name','state','attempts')} for r in result['steps']]},ensure_ascii=False,indent=2))
if __name__=='__main__':main()
