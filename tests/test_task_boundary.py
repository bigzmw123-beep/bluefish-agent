import tempfile,unittest,json
from pathlib import Path
from bluefish_agent.assistant import JobStore
from bluefish_agent.shared_sessions import Conversations,SharedWorker
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.task_boundary import TaskBoundary,ComputerExecutor
from test_shared_sessions import FakeChannel


class BoundaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name);self.store=JobStore(self.root/'data')
        self.convs=Conversations(self.store,self.root/'work');self.core=AssistantCore(self.store,self.convs)
        self.boundary=TaskBoundary(self.core.projects);self.channel=FakeChannel()
        self.worker=SharedWorker(self.store,self.channel,self.convs,context_provider=self.boundary.brief,conversation_provider=self.boundary.conversation)
        self.core.register('dsh_desktop',ComputerExecutor(self.worker))

    async def test_payload_excludes_chat_and_persona_and_active_chat_unchanged(self):
        chat=self.convs.active('owner');project=self.core.projects.for_conversation('owner',chat['id'])
        self.core.projects.update('owner',project['id'],'Explicit project requirement')
        self.core.projects.append('owner',chat['id'],'private','user','PRIVATE_DIARY_SENTINEL')
        job=self.core.submit('owner','1','Generate report.md')
        await self.core.run_once()
        prompt=self.channel.sent[0]['text']
        self.assertIn('Explicit project requirement',prompt);self.assertIn('Generate report.md',prompt)
        self.assertNotIn('PRIVATE_DIARY_SENTINEL',prompt);self.assertNotIn('人格',prompt)
        self.assertEqual(self.convs.active('owner')['id'],chat['id'])
        execution=self.boundary.conversation(job)
        self.assertNotEqual(execution['id'],chat['id']);self.assertTrue(self.boundary.is_execution(execution['id']))
        view=self.core.projects.board_conversations()
        self.assertEqual([c['id'] for c in view],[chat['id']])
        self.assertEqual(view[0]['execution_session_id'],execution['session_id'])
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'completed')

    async def test_project_executor_reused_across_chats_and_core_restart(self):
        chat=self.convs.active('owner');project=self.core.projects.for_conversation('owner',chat['id'])
        first=self.boundary.for_conversation(chat)
        second=self.convs.new('owner');self.core.projects.bind('owner',project['id'],second['id'])
        self.assertEqual(self.boundary.for_conversation(second)['id'],first['id'])
        self.assertEqual(TaskBoundary(self.core.projects).for_conversation(second)['id'],first['id'])
        selected=self.core.projects.select('owner',project['id'])
        self.assertFalse(self.boundary.is_execution(selected['id']))

    async def test_projects_and_owners_do_not_share_execution_sessions(self):
        a=self.boundary.for_conversation(self.convs.active('owner'))
        project=self.core.projects.create('owner','Another');chat=self.core.projects.select('owner',project['id'])
        b=self.boundary.for_conversation(chat)
        c=self.boundary.for_conversation(self.convs.active('other'))
        self.assertEqual(len({a['id'],b['id'],c['id']}),3)

    async def test_old_task_followup_migrates_only_verified_parent_artifact(self):
        chat=self.convs.active('owner')
        legacy=self.store.create('owner','old','old task',conversation_id=chat['id'])
        self.store.claim();old=self.root/'work'/legacy['id']/'outputs';old.mkdir(parents=True)
        (old/'old.md').write_text('verified legacy file','utf-8')
        from bluefish_agent.assistant import artifacts_in
        self.store.update(legacy['id'],session_id='session-old')
        self.store.finish(legacy['id'],'completed','old outcome',artifacts=artifacts_in(old.parent))
        child=self.core.submit('owner','new','revise old.md',parent_id=legacy['id'])
        await self.core.run_once();execution=self.boundary.conversation(child)
        self.assertNotEqual(execution['session_id'],'session-old')
        migrated=Path(execution['workspace'])/'inputs'/('parent-'+legacy['id'])/'old.md'
        self.assertEqual(migrated.read_text('utf-8'),'verified legacy file')
