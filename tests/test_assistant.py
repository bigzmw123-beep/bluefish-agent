import asyncio,json,os,sys,tempfile,unittest
from pathlib import Path
from bluefish_agent.assistant import JobStore,DshWorker,artifacts_in,confined

FAKE='''import sys,json,time
from pathlib import Path
task=sys.stdin.read()
print(json.dumps({'type':'session','sessionId':'synthetic-session'}),flush=True)
if 'cancel-probe' in task:time.sleep(60)
out=Path('outputs');out.mkdir(exist_ok=True)
(out/'report.md').write_text('Synthetic result',encoding='utf-8')
if 'missing-receipt' not in task:
 (out/'result.json').write_text(json.dumps({'completed':'refuse-probe' not in task,'summary':'Synthetic result','verification':'Read output','limitations':''}))
print(json.dumps({'type':'tool_call','tool':'write'}),flush=True)
print(json.dumps({'type':'status','phase':'turn_end','reason':{'kind':'completed'}}),flush=True)
print(json.dumps({'type':'final','text':'Synthetic result'}),flush=True)
'''

class StoreTests(unittest.TestCase):
    def setUp(self):self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=JobStore(self.root/'data')
    def tearDown(self):self.temp.cleanup()
    def test_request_dedup_and_scope_isolation(self):
        a=self.store.create('owner','message','test');b=self.store.create('owner','message','test')
        self.assertEqual(a['id'],b['id'])
        with self.assertRaises(ValueError):self.store.create('owner','message','changed')
        with self.assertRaises(ValueError):self.store.get(a['id'],'other')
        self.assertEqual(self.store.list('other'),[])
    def test_global_single_claim_and_queued_cancel(self):
        a=self.store.create('owner','a','test');b=self.store.create('owner','b','test')
        self.assertEqual(self.store.claim()['id'],a['id']);self.assertIsNone(JobStore(self.root/'data').claim())
        self.assertEqual(self.store.cancel(b['id'],'owner')['state'],'cancelled')
        self.store.finish(a['id'],'completed','done');self.assertIsNone(self.store.claim())
    def test_interrupted_work_and_ambiguous_notifications_do_not_replay(self):
        job=self.store.create('owner','a','test');self.store.claim();event=self.store.claim_event()
        self.assertEqual(self.store.recover(),1);self.assertEqual(self.store.get(job['id'],'owner')['state'],'interrupted');self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.event_counts()['uncertain'],1)
        self.assertNotEqual(self.store.claim_event()['id'],event['id'])
    def test_cancellation_wins_completion_race(self):
        job=self.store.create('owner','a','test');self.store.claim();self.store.cancel(job['id'],'owner');self.store.finish(job['id'],'completed','done')
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'cancelled')
    def test_artifact_hashes_secret_filter_and_escape(self):
        workspace=self.root/'task';out=workspace/'outputs';out.mkdir(parents=True)
        (out/'report.md').write_text('good');(out/'api-key.txt').write_text('private');(out/'result.json').write_text('{}');(out/'secret-copy.md').write_text('value')
        self.assertEqual([a['name'] for a in artifacts_in(workspace)],['report.md'])
        with self.assertRaises(ValueError):confined(workspace,self.root/'outside')
        (out/'data.md').write_text('KNOWN_SECRET')
        self.assertNotIn('data.md',[a['name'] for a in artifacts_in(workspace,['KNOWN_SECRET'])])

class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);self.store=JobStore(self.root/'data');script=self.root/'fake.py';script.write_text(FAKE)
        self.worker=DshWorker(self.store,[sys.executable,str(script)],lambda:dict(os.environ),self.root/'tasks',self.root/'profile.yml',30)
    async def asyncTearDown(self):await self.worker.stop();self.temp.cleanup()
    async def test_real_subprocess_receipt_and_artifact_verified(self):
        job=self.store.create('owner','a','create report');await self.worker.run_job(self.store.claim());result=self.store.get(job['id'],'owner')
        self.assertEqual(result['state'],'completed');self.assertEqual(result['artifacts'][0]['name'],'report.md');self.assertEqual(result['session_id'],'synthetic-session')
    async def test_process_exit_without_completion_receipt_is_not_success(self):
        job=self.store.create('owner','a','missing-receipt');await self.worker.run_job(self.store.claim())
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'failed')
    async def test_dsh_refusal_is_not_reported_as_completion(self):
        job=self.store.create('owner','a','refuse-probe');await self.worker.run_job(self.store.claim())
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'failed')
    async def test_cancel_kills_child_and_keeps_task_cancelled(self):
        job=self.store.create('owner','a','cancel-probe');run=asyncio.create_task(self.worker.run_job(self.store.claim()))
        for _ in range(500):
            if self.worker.process or run.done():break
            await asyncio.sleep(.02)
        self.assertIsNotNone(self.worker.process);self.store.cancel(job['id'],'owner');await asyncio.wait_for(run,8)
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'cancelled');self.assertIsNone(self.worker.process)

    async def test_explicit_acceptance_failure_is_partial(self):
        job=self.store.create('owner','rules','create report',acceptance=[{'file':'report.md','contains':['missing requirement']}])
        await self.worker.run_job(self.store.claim())
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'partial')
        events=self.store.conversation(job['id'],'owner')['messages']
        self.assertTrue(any(e['kind']=='acceptance' and not json.loads(e['text'])['file_checks_passed'] for e in events))
