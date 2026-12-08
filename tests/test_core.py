from contextlib import closing
from pathlib import Path
import asyncio,json,sqlite3,tempfile,unittest
from bluefish_agent.demo import workflow
from bluefish_agent.tasks import Engine,Step,UncertainWrite,TaskBusy
from bluefish_agent.security import Policies,AccessDenied
from bluefish_agent.retrieval import reciprocal_rank_fusion,VersionedCache
from bluefish_agent.telemetry import Tracer

class CoreTests(unittest.TestCase):
    def setUp(self):self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
    def tearDown(self):self.temp.cleanup()
    def test_fusion_preserves_lexical_only_candidate(self):
        rows=reciprocal_rank_fusion([{'id':'only-lexical'}],[{'id':'only-vector'}]);self.assertEqual({r['id'] for r in rows},{'only-lexical','only-vector'})
    def test_fusion_deduplicates_each_route(self):
        self.assertEqual(len(reciprocal_rank_fusion([{'id':'a'},{'id':'a'}],[{'id':'a'}])),1)
    def test_cache_isolation_revision_and_filter(self):
        c=VersionedCache();c.put('a',1,'q',['x'],('private',))
        self.assertEqual(c.get('a',1,'q',('private',)),['x']);self.assertIsNone(c.get('b',1,'q',('private',)));self.assertIsNone(c.get('a',2,'q',('private',)));self.assertIsNone(c.get('a',1,'q',('public',)))
    def test_distinct_client_keys_and_explicit_permissions(self):
        p=Policies(self.root/'policy.db');a=p.issue('a',['read'],['scope-a']);b=p.issue('b',['write'],['scope-b'])
        self.assertNotEqual(a,b);self.assertEqual(p.authorize(a,'read','scope-a'),'a')
        for args in [(a,'write','scope-a'),(a,'read','scope-b'),('wrong','read','scope-a')]:
            with self.assertRaises(AccessDenied):p.authorize(*args)
        p.revoke('a')
        with self.assertRaises(AccessDenied):p.authorize(a,'read','scope-a')
    def test_rate_limit(self):
        p=Policies(self.root/'p.db');key=p.issue('x',['read'],['a'],quota=1);p.authorize(key,'read','a')
        with self.assertRaises(AccessDenied):p.authorize(key,'read','a')
    def test_trace_contains_metadata_not_content(self):
        trace=Tracer(self.root/'trace.jsonl')
        with trace.span('llm',prompt='PRIVATE_SECRET',tool='test'):pass
        raw=trace.path.read_text();self.assertNotIn('PRIVATE_SECRET',raw);self.assertIn('duration_ms',raw)

class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
    async def asyncTearDown(self):self.temp.cleanup()
    async def test_complete_workflow_and_restart_do_not_repeat(self):
        e=workflow(self.root);tid=e.create({'mode':'test'},'id');first=await e.run(tid)
        restarted=workflow(self.root);second=await restarted.run(tid)
        self.assertEqual(first['task']['state'],'done');self.assertTrue(all(s['attempts']==1 for s in second['steps']))
    async def test_failed_read_retries(self):
        calls=[]
        async def read(ctx):
            calls.append(1)
            if len(calls)==1:raise ConnectionError()
            return {'ok':True}
        e=Engine(self.root/'task.db',[Step('read')],{'read':read});tid=e.create({});await e.run(tid);self.assertEqual(len(calls),2)
    async def test_write_exception_never_retries_even_after_restart(self):
        calls=[]
        async def write(ctx):calls.append(1);raise ConnectionError('May already be delivered')
        e=Engine(self.root/'task.db',[Step('write',True)],{'write':write});tid=e.create({})
        for _ in range(2):
            with self.assertRaises(UncertainWrite):await e.run(tid)
        self.assertEqual(len(calls),1)
        e.resolve(tid,0,{'verified_receipt':'manual'});self.assertEqual((await e.run(tid))['task']['state'],'done')
    async def test_crash_during_write_requires_operator(self):
        async def write(ctx):raise AssertionError('Should not execute')
        e=Engine(self.root/'task.db',[Step('write',True)],{'write':write});tid=e.create({})
        with closing(sqlite3.connect(e.path)) as db,db:db.execute("UPDATE steps SET state='running' WHERE task=?",(tid,))
        with self.assertRaises(UncertainWrite):await e.run(tid)
    async def test_cancel_prevents_execution(self):
        async def read(ctx):raise AssertionError('Should not execute')
        e=Engine(self.root/'task.db',[Step('read')],{'read':read});tid=e.create({});e.cancel(tid)
        self.assertEqual((await e.run(tid))['task']['state'],'cancelled')
    async def test_idempotency_key_rejects_changed_input(self):
        e=Engine(self.root/'task.db',[],{});e.create({'a':1},'same')
        with self.assertRaises(ValueError):e.create({'a':2},'same')
    async def test_active_lease_rejects_second_runner(self):
        e=Engine(self.root/'task.db',[],{});tid=e.create({})
        with closing(sqlite3.connect(e.path)) as db,db:db.execute('UPDATE tasks SET lease_until=9999999999 WHERE id=?',(tid,))
        with self.assertRaises(TaskBusy):await e.run(tid)
    async def test_path_traversal_task_id_rejected(self):
        e=Engine(self.root/'task.db',[],{})
        with self.assertRaises(ValueError):e.create({},'../../outside')
    async def test_plan_change_cannot_silently_resume(self):
        e=Engine(self.root/'task.db',[],{});tid=e.create({})
        changed=Engine(e.path,[Step('new')],{})
        with self.assertRaises(ValueError):await changed.run(tid)
    async def test_verified_review_writes_memory_once(self):
        from bluefish_agent.workflows import game_review
        written=[]
        async def retrieve(scope,query):return {'success':True,'records':[{'text':'管理员赢1手，肥鱼赢2手'}]}
        async def summarize(query,records):return '合成复盘：管理员赢1手，肥鱼赢2手，缺少逐步记录。'
        async def remember(scope,identity,text):written.append(identity)
        e=game_review(self.root,retrieve,summarize,remember);tid=e.create({'scope':'owner','query':'复盘'})
        await e.run(tid);await e.run(tid)
        self.assertEqual(written,[tid]);self.assertEqual(e.snapshot(tid)['task']['state'],'done')

if __name__=='__main__':unittest.main()
