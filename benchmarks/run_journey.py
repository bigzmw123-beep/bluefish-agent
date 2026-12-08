"""Exercise the installed Store implementation against isolated synthetic databases."""
import argparse,hashlib,importlib.util,json,tempfile,time
from pathlib import Path
from bluefish_agent.metrics import rate

def run(source):
    source=Path(source);spec=importlib.util.spec_from_file_location('journey_store',source);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    rows=[]
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        for n in range(10):
            store=module.Store(root/f'journey-{n}.sqlite3');scope='owner';day=f'2026-11-{n+1:02d}'
            def check(name,ok):rows.append({'journey':n,'check':name,'passed':bool(ok)})
            store.append(scope,'first',1,'human','我最喜欢桃子茶。')
            store.append(scope,'correction',2,'human','纠正：我现在最喜欢柠檬茶，以这个为准。')
            store.append('other','secret',3,'human','另一群独立暗号：紫色灯塔。')
            for i in range(200):store.append(scope,f'noise-{i}',i+3,'human',f'合成闲聊第{i}条，今天散步。')
            check('scope_isolation',not store.search(scope,'紫色灯塔',include_archive=True))
            context=store.context(scope,'我现在最喜欢喝什么茶',budget=2000,recent_limit=8,recent_budget=600)
            check('recall_beyond_recent_window','柠檬茶' in context)
            checkpoint,pending=store.pending(scope,batch=500);end=pending[-1]['seq']
            store.checkpoint(scope,1,end,'最近对话摘要：管理员纠正偏好，现在喜欢柠檬茶。',['最新饮料偏好：柠檬茶，桃子茶已过时。'])
            check('checkpoint_cursor',store.pending(scope)[0]['upto']==end and not store.pending(scope)[1])
            store.checkpoint(scope,1,end-1,'过期摘要',[])
            check('stale_checkpoint_ignored',store.pending(scope)[0]['summary']!='过期摘要')
            store=module.Store(store.path)
            check('restart_recall','柠檬茶' in store.context(scope,'喝什么茶',budget=1600))
            store.activity(scope,'post','qzone',day,'draft','喜欢小海豹','synthetic',1)
            check('draft_not_published',store.self_entries(scope,'qzone')[0]['status']=='draft')
            store.activity(scope,'post','qzone',day,'uncertain','喜欢小海豹','synthetic',2)
            check('uncertain_not_published',store.self_entries(scope,'qzone')[0]['status']=='uncertain')
            store.activity(scope,'post','qzone',day,'published','改成喜欢海盐饼干','synthetic',3)
            entries=store.self_entries(scope,'qzone')
            check('source_update_replaces',len(entries)==1 and '海盐饼干' in entries[0]['body'])
            check('removed_text_not_in_index',not store.search(scope,'小海豹'))
            check('duplicate_activity_idempotent',not store.activity(scope,'post','qzone',day,'published','改成喜欢海盐饼干','synthetic',3))
            store.activity(scope,'diary','diary',day,'saved','今天输了不服，下次再战。','synthetic',4)
            check('diary_recall','不服' in store.activity_context(scope,'日记'))
            store.remember_game(scope,'session','进行中：肥鱼领先。',True);store.remember_game(scope,'session','结束：肥鱼赢2局，管理员赢1局。',False)
            check('finished_game_compacts','进行中' not in store.game_context(scope) and '赢2局' in store.game_context(scope))
            bundle=root/f'export-{n}.jsonl';store.export(bundle);restored=module.Store(root/f'restored-{n}.sqlite3');restored.import_bundle(bundle,{'owner':'new-owner','other':'new-other'})
            check('migration_scoped_recall','柠檬茶' in restored.context('new-owner','喜欢什么茶') and not restored.search('new-owner','紫色灯塔',include_archive=True))
            check('migration_activity','海盐饼干' in restored.activity_context('new-owner','空间'))
            try:restored.import_bundle(bundle)
            except ValueError:rejected=True
            else:rejected=False
            check('migration_refuses_overwrite',rejected)
    return {'implementation_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'synthetic':True,'journeys':10,'simulated_days':10,'real_days_observed':0,'llm_calls':0,'limitations':['Simulated timestamps and isolated databases, not ten days of uptime.','Recall checks do not judge whether a model uses the newest fact correctly.','Repeated scenario template families.'],'summary':rate(sum(r['passed'] for r in rows),len(rows)),'cases':rows,'failures':[r for r in rows if not r['passed']]}

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--store',required=True);p.add_argument('--output',default='artifacts/memory-journey.json');args=p.parse_args();result=run(args.store);path=Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf-8');print(json.dumps({'summary':result['summary'],'failures':result['failures']},ensure_ascii=False))
    if result['failures']:raise SystemExit(1)
