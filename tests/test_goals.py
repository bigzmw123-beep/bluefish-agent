import asyncio,json,tempfile,unittest
from pathlib import Path
from unittest.mock import AsyncMock
from bluefish_agent.assistant import JobStore,artifacts_in
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.goals import Goals,validate_plan,quiet_hour,needs_review
from bluefish_agent.task_context import context
from bluefish_agent.validation import InvalidOutput


def plan(review=False):
    return {'question':'','steps':[{'title':'资料','task':'生成 source.md，包含 fact。','depends':[],'acceptance':[{'file':'source.md','contains':['fact']}],'review':review},{'title':'总结','task':'根据上一步生成 summary.md，包含 fact。','depends':[0],'acceptance':[{'file':'summary.md','contains':['fact']}],'review':False}]}


class FileExecutor:
    def __init__(self,store,root):self.store=store;self.root=root;self.calls=[];self.corrupt=False
    async def run_job(self,job):
        self.calls.append(job['id']);out=self.root/job['id']/'outputs';out.mkdir(parents=True)
        for rule in context(self.store,job['id'])['acceptance']:(out/rule['file']).write_text('fact','utf-8')
        files=artifacts_in(out.parent);self.store.finish(job['id'],'completed','verified',artifacts=files)
        if self.corrupt:(out/files[0]['name']).write_text('changed','utf-8')
    async def stop(self):pass


class GoalTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup);self.root=Path(self.temp.name)
        self.store=JobStore(self.root/'data');self.convs=Conversations(self.store,self.root/'work');self.core=AssistantCore(self.store,self.convs)
        self.executor=FileExecutor(self.store,self.root/'work');self.core.register('dsh_desktop',self.executor)
        self.now=1000.;self.goals=Goals(self.core,lambda:self.now)

    async def ready(self,**kwargs):
        g=self.goals.create('owner','整理资料并生成总结',**kwargs)
        await self.goals.plan(g,AsyncMock(return_value=json.dumps(plan())))
        return self.goals.get('owner',g['id'])

    def current(self,g):return self.goals.get('owner',g['id'])

    async def test_plan_requires_explicit_start_and_rejects_stale_hash(self):
        g=await self.ready();await self.goals.tick(g);self.assertEqual(self.store.list(),[])
        with self.assertRaises(ValueError):self.goals.control('owner',g['id'],'start','old')
        with self.assertRaises(ValueError):self.goals.get('other',g['id'])
        self.assertEqual(self.current(g)['state'],'ready')

    async def test_sequential_execution_acceptance_final_delivery_and_no_replay(self):
        g=await self.ready();self.goals.control('owner',g['id'],'start',g['plan_hash'])
        await self.goals.tick(self.current(g));self.assertEqual(len(self.store.list()),1)
        await self.core.run_once();await self.goals.tick(self.current(g))
        self.assertEqual(len(self.store.list()),2)
        await self.core.run_once();await self.goals.tick(self.current(g))
        self.assertEqual(self.current(g)['state'],'completed')
        await self.goals.tick(self.current(g));self.assertEqual(len(self.executor.calls),2)
        events=self.store.event_counts();self.assertEqual(events.get('pending'),1)
        self.assertEqual(self.current(g)['used_tasks'],2)
        self.assertEqual(self.current(g)['metrics']['planning_requests'],1)
        self.assertGreaterEqual(self.current(g)['metrics']['execution_seconds'],0)

    async def test_pause_resume_and_stop_do_not_dispatch_more_steps(self):
        g=await self.ready();self.goals.control('owner',g['id'],'start',g['plan_hash'])
        await self.goals.tick(self.current(g));self.goals.control('owner',g['id'],'pause')
        await self.core.run_once();await self.goals.tick(self.current(g));self.assertEqual(len(self.store.list()),1)
        self.goals.control('owner',g['id'],'resume',g['plan_hash']);await self.goals.tick(self.current(g))
        self.goals.control('owner',g['id'],'stop');await self.goals.tick(self.current(g))
        self.assertEqual(self.current(g)['state'],'paused');self.assertFalse(await self.core.run_once())

    async def test_budget_and_deadline_stop_current_target_only(self):
        g=await self.ready(window_seconds=60);self.goals.control('owner',g['id'],'start',g['plan_hash']);await self.goals.tick(self.current(g))
        unrelated=self.core.submit('owner','unrelated','ordinary task')
        self.now+=61;await self.goals.tick(self.current(g))
        self.assertEqual(self.current(g)['state'],'blocked')
        self.assertEqual(self.store.get(unrelated['id'],'owner')['state'],'queued')
        self.assertEqual(self.current(g)['used_tasks'],1)

    async def test_pause_does_not_extend_current_task_authorization_window(self):
        g=await self.ready(window_seconds=60);self.goals.control('owner',g['id'],'start',g['plan_hash']);await self.goals.tick(self.current(g))
        self.goals.control('owner',g['id'],'pause');self.now+=61;await self.goals.tick(self.current(g))
        self.assertEqual(self.current(g)['state'],'blocked')
        self.assertEqual(self.store.list()[0]['state'],'cancelled')

    async def test_corrupted_file_cannot_complete_goal(self):
        self.executor.corrupt=True;g=await self.ready();self.goals.control('owner',g['id'],'start',g['plan_hash'])
        await self.goals.tick(self.current(g));await self.core.run_once();await self.goals.tick(self.current(g))
        self.assertEqual(self.current(g)['state'],'blocked');self.assertEqual(len(self.store.list()),1)

    async def test_unknown_job_blocks_and_requires_user_replan(self):
        g=await self.ready();self.goals.control('owner',g['id'],'start',g['plan_hash']);await self.goals.tick(self.current(g))
        job=self.store.claim();self.store.finish(job['id'],'interrupted',error='unknown')
        await self.goals.tick(self.current(g));await self.goals.tick(self.current(g))
        self.assertEqual(self.current(g)['state'],'blocked');self.assertEqual(len(self.store.list()),1)
        with self.assertRaises(ValueError):self.goals.control('owner',g['id'],'resume',g['plan_hash'])
        newer=self.goals.control('owner',g['id'],'replan',objective='只整理剩余资料，不重复未知任务')
        self.assertEqual(newer['revision'],2);self.assertEqual(newer['used_tasks'],1)
        self.assertEqual(len(newer['steps']),2)

    async def test_partial_result_proposes_bounded_revision_without_silent_execution(self):
        g=await self.ready();self.goals.control('owner',g['id'],'start',g['plan_hash']);await self.goals.tick(self.current(g))
        job=self.store.claim();self.store.finish(job['id'],'partial','部分完成，缺少验收文件')
        await self.goals.tick(self.current(g));changed=self.current(g)
        self.assertEqual((changed['state'],changed['revision'],changed['auto_replans']),('draft',2,1))
        await self.goals.plan(changed,AsyncMock(return_value=json.dumps(plan())))
        await self.goals.tick(self.current(g))
        self.assertEqual(self.current(g)['state'],'ready');self.assertEqual(len(self.store.list()),1)

    async def test_review_gate_and_step_bound_approval(self):
        g=self.goals.create('owner','资料');await self.goals.plan(g,AsyncMock(return_value=json.dumps(plan(True))))
        g=self.current(g);self.goals.control('owner',g['id'],'start',g['plan_hash']);await self.goals.tick(self.current(g))
        self.assertEqual(self.current(g)['state'],'review');self.assertEqual(self.store.list(),[])
        with self.assertRaises(ValueError):self.goals.control('owner',g['id'],'approve','changed',0)
        self.goals.control('owner',g['id'],'approve',g['plan_hash'],0);await self.goals.tick(self.current(g));self.assertEqual(len(self.store.list()),1)

    async def test_cross_day_reconstruction_reconciles_completed_job(self):
        g=await self.ready(window_seconds=604800);self.goals.control('owner',g['id'],'start',g['plan_hash'])
        await self.goals.tick(self.current(g));await self.core.run_once()
        self.now+=3*86400
        rebuilt=Goals(self.core,lambda:self.now);await rebuilt.tick(rebuilt.get('owner',g['id']))
        self.assertEqual(len(self.executor.calls),1);self.assertEqual(len(self.store.list()),2)
        await self.core.run_once();await rebuilt.tick(rebuilt.get('owner',g['id']))
        self.assertEqual(rebuilt.get('owner',g['id'])['state'],'completed')

    async def test_plan_question_and_generation_failure_do_not_execute(self):
        g=self.goals.create('owner','登录其他账号')
        await self.goals.plan(g,AsyncMock(return_value=json.dumps({'question':'缺少可用能力','steps':[]})))
        self.assertEqual(self.current(g)['state'],'blocked');self.assertEqual(self.store.list(),[])

    async def test_plan_over_remaining_budget_is_not_authorized(self):
        g=await self.ready(max_tasks=1)
        self.assertEqual(g['state'],'blocked');self.assertEqual(self.store.list(),[])

    async def test_dispatch_crash_reconciles_existing_job_without_extra_budget(self):
        g=await self.ready();self.goals.control('owner',g['id'],'start',g['plan_hash']);await self.goals.tick(self.current(g))
        with self.store.db() as db:db.execute("UPDATE goal_steps SET job='',state='dispatching' WHERE goal=? AND position=0",(g['id'],))
        self.goals.control('owner',g['id'],'pause')
        rebuilt=Goals(self.core,lambda:self.now);await rebuilt.tick(rebuilt.get('owner',g['id']))
        self.assertEqual(len(self.store.list()),1);self.assertEqual(self.current(g)['used_tasks'],1)
        self.assertTrue(self.current(g)['steps'][0]['job'])

    async def test_invalid_plan_is_repaired_before_dispatch(self):
        g=self.goals.create('owner','资料')
        model=AsyncMock(side_effect=['bad json',json.dumps(plan())]);await self.goals.plan(g,model)
        self.assertEqual(self.current(g)['state'],'ready');self.assertEqual(self.store.list(),[])
        self.assertEqual(self.current(g)['metrics']['planning_requests'],2)

    async def test_creation_dedup_and_notifications_unknown_not_replayed(self):
        first=self.goals.create('owner','资料',request_key='native')
        self.assertEqual(first['id'],self.goals.create('owner','资料',request_key='native')['id'])
        with self.assertRaises(ValueError):self.goals.create('owner','different',request_key='native')
        await self.goals.plan(first,AsyncMock(return_value=json.dumps(plan())))
        n=self.goals.claim_notice();self.goals.notice_receipt(n['id'],False)
        self.assertIsNone(self.goals.claim_notice())

    def test_invalid_dependency_identity_and_path_rejected(self):
        for mutate in [lambda p:p['steps'][0].update(depends=[0]),lambda p:p['steps'][0]['acceptance'][0].update(file='../outside.md'),lambda p:p['steps'][0].update(user_id='fake')]:
            p=plan();mutate(p)
            with self.assertRaises(InvalidOutput):validate_plan(json.dumps(p))
        p=plan();p['steps'][0]['task']='运行新脚本';self.assertTrue(validate_plan(json.dumps(p))['steps'][0]['review'])

    def test_quiet_hours_cross_midnight_and_opt_out(self):
        self.assertTrue(quiet_hour(23));self.assertTrue(quiet_hour(7));self.assertFalse(quiet_hour(8))
        self.assertFalse(quiet_hour(3,0,0));self.assertTrue(quiet_hour(12,10,14))

    def test_negative_restrictions_do_not_turn_document_work_into_code_approval(self):
        self.assertFalse(needs_review('复制文档。不要修改代码，不安装软件，禁止运行脚本。'))
        self.assertTrue(needs_review('不要发布，但是需要运行脚本。'))
        self.assertTrue(needs_review('不安装新软件，并修改代码。'))
        p=plan();p['steps'][0]['task']='生成资料文档。不要修改代码，不安装。'
        self.assertFalse(validate_plan(json.dumps(p))['steps'][0]['review'])

    def test_quiet_goal_attachment_does_not_block_normal_task_notifications(self):
        goal_job=self.core.submit('owner','goal-file','document',origin='goal')
        with self.store.db() as db:self.store._event(db,goal_job['id'],'file-0',{'name':'document.md'},force=True)
        normal=self.core.submit('owner','normal-file','ordinary task')
        notice=self.store.claim_event(exclude_goal=True)
        self.assertEqual(notice['job'],normal['id'])
        self.assertIsNone(self.store.claim_event(exclude_goal=True))
        self.assertEqual(self.store.claim_event()['job'],goal_job['id'])
