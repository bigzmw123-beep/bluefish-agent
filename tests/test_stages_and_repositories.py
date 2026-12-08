import asyncio,json,tempfile,unittest,subprocess
from pathlib import Path
from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.goals import Goals
from bluefish_agent.stage_workflows import StageWorkflows
from bluefish_agent.repository_delivery import Repositories
from bluefish_agent.task_boundary import TaskBoundary
from test_goals import FileExecutor

class StageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.store=JobStore(self.root/'data');self.convs=Conversations(self.store,self.root/'work');self.core=AssistantCore(self.store,self.convs);self.executor=FileExecutor(self.store,self.root/'work');self.core.register('dsh_desktop',self.executor);self.goals=Goals(self.core);self.stages=StageWorkflows(self.goals)
    async def test_fixed_stages_pause_restart_and_code_gate(self):
        g=self.stages.create('o','测试三阶段',request_key='stage');self.assertEqual(len(g['steps']),3);self.assertEqual(g['policy'],'fixed')
        self.assertEqual(g['id'],self.stages.create('o','测试三阶段',request_key='stage')['id']);self.assertEqual(g['metrics']['planning_requests'],0)
        self.goals.control('o',g['id'],'start',g['plan_hash']);await self.goals.tick(self.goals.get('o',g['id']));await self.core.run_once()
        self.goals.control('o',g['id'],'pause');await self.goals.tick(self.goals.get('o',g['id']))
        rebuilt=Goals(self.core);g=rebuilt.get('o',g['id']);self.assertEqual(g['steps'][0]['state'],'done');self.assertFalse(g['steps'][1]['job'])
        rebuilt.control('o',g['id'],'resume',g['plan_hash']);await rebuilt.tick(rebuilt.get('o',g['id']));await self.core.run_once();await rebuilt.tick(rebuilt.get('o',g['id']))
        g=rebuilt.get('o',g['id']);self.assertEqual(g['state'],'review');self.assertFalse(g['steps'][2]['job']);self.assertEqual(len(self.executor.calls),2)
    async def test_repair_preserves_completed_stage_and_changes_version_hash(self):
        g=self.stages.create('o','修复阶段',stages='research,design',request_key='repair');self.goals.control('o',g['id'],'start',g['plan_hash'])
        await self.goals.tick(self.goals.get('o',g['id']));await self.core.run_once();await self.goals.tick(self.goals.get('o',g['id']))
        pending=self.store.claim();self.store.finish(pending['id'],'partial','need repair');await self.goals.tick(self.goals.get('o',g['id']))
        blocked=self.goals.get('o',g['id']);self.assertEqual(blocked['state'],'blocked');self.assertEqual(blocked['revision'],1)
        repaired=self.stages.repair('o',g['id'],1,'',blocked['plan_hash']);steps=[s for s in repaired['steps'] if s['revision']==2]
        self.assertEqual(self.stages.create('o','修复阶段',stages='research,design',request_key='repair')['revision'],2)
        self.assertEqual(steps[0]['state'],'done');self.assertEqual(steps[0]['job'],blocked['steps'][0]['job']);self.assertFalse(steps[1]['job']);self.assertNotEqual(repaired['plan_hash'],blocked['plan_hash']);self.assertEqual(repaired['used_tasks'],2)
        with self.assertRaises(ValueError):self.goals.control('o',g['id'],'start',blocked['plan_hash'])
        self.goals.control('o',g['id'],'start',repaired['plan_hash']);await self.goals.tick(self.goals.get('o',g['id']));await self.core.run_once();await self.goals.tick(self.goals.get('o',g['id']))
        self.assertEqual(self.goals.get('o',g['id'])['state'],'completed');self.assertEqual(len(self.executor.calls),2)
    async def test_invalid_pipeline_leaves_no_adaptive_draft(self):
        with self.assertRaises(ValueError):self.stages.create('o','x',max_tasks=1)
        self.assertEqual(self.goals.list('o'),[])

class RepositoryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.source=self.root/'source';self.source.mkdir();self.store=JobStore(self.root/'data');self.service=Repositories(self.store,self.root/'work')
        self.service.git(self.source,'init','--initial-branch=main');(self.source/'app.py').write_text('print(1)\n','utf-8');self.service.git(self.source,'add','app.py');self.service.git(self.source,'-c','user.name=Test','-c','user.email=test@example.invalid','commit','-m','initial')
    def test_worktree_delivery_includes_new_files_and_preserves_source(self):
        self.service.git(self.source,'config','color.ui','always')
        (self.source/'app.py').write_text('owner uncommitted\n','utf-8');record=self.service.prepare('o','p',self.source);self.assertTrue(record['source_dirty']);tree=Path(record['repository'])
        self.assertEqual((tree/'app.py').read_text(),'print(1)\n');(tree/'app.py').write_text('print(2)\n','utf-8');(tree/'new.py').write_text('value=2\n','utf-8')
        delivery=self.service.deliver('o','p');patch=self.service.patch('o','p',delivery['id']);text=patch.read_text('utf-8');self.assertIn('new.py',text);self.assertIn('+print(2)',text);self.assertEqual((self.source/'app.py').read_text(),'owner uncommitted\n')
        self.service.git(self.source,'apply','--check','--cached',str(patch))
        self.assertEqual(self.service.git(self.source,'branch','--show-current').strip(),b'main')
        self.assertEqual(delivery['id'],self.service.deliver('o','p')['id'])
        with self.assertRaises(ValueError):self.service.patch('stranger','p',delivery['id'])
        patch.write_text('changed','utf-8')
        with self.assertRaises(ValueError):self.service.patch('o','p',delivery['id'])
    def test_credential_delivery_and_busy_project_rejected(self):
        record=self.service.prepare('o','p',self.source);(Path(record['repository'])/'.env').write_text('PRIVATE=example','utf-8')
        with self.assertRaises(ValueError):self.service.deliver('o','p')
        self.store.create('o','busy','task',project_id='p')
        with self.assertRaises(ValueError):self.service.deliver('o','p')
    def test_authorized_repo_binds_execution_container(self):
        convs=Conversations(self.store,self.root/'work');core=AssistantCore(self.store,convs);core.register('dsh_desktop',object());chat=convs.active('o');p=core.projects.for_conversation('o',chat['id']);record=self.service.prepare('o',p['id'],self.source)
        boundary=TaskBoundary(core.projects);job=core.submit('o','repo-task','implement');execution=boundary.conversation(job)
        self.assertEqual(Path(execution['workspace']),Path(record['container']));self.assertTrue((Path(execution['workspace'])/'repo/app.py').is_file());self.assertIn('repo/',asyncio.run(boundary.brief(job)))
    def test_changed_checkout_is_not_silently_reused(self):
        record=self.service.prepare('o','p',self.source);tree=Path(record['repository']);self.service.git(tree,'checkout','--detach')
        with self.assertRaises(ValueError):self.service.status('o','p')
        with self.assertRaises(ValueError):self.service.prepare('o','p',self.source)
