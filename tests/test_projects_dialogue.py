import tempfile,unittest,json
from pathlib import Path
from unittest.mock import AsyncMock
from bluefish_agent.assistant import JobStore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.dialogue import DialogueExecutor,validate_decision
from bluefish_agent.task_context import context
from bluefish_agent.validation import InvalidOutput


class Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.store=JobStore(Path(self.temp.name)/'data')
        self.convs=Conversations(self.store,Path(self.temp.name)/'work')
        self.core=AssistantCore(self.store,self.convs);self.p=self.core.projects
        self.computer=AsyncMock();self.generate=AsyncMock(return_value='{"route":"reply","reply":"hello"}')
        self.software=AsyncMock(return_value={'success':True,'results':[{'success':True,'text':'found'}]})
        self.dialogue=DialogueExecutor(self.store,self.p,self.generate,self.software,self.computer)
        self.core.register('dialogue',self.dialogue);self.core.register('dsh_desktop',self.computer)

    async def test_chat_is_independent_of_desktop_and_durable(self):
        job=self.core.submit('owner','1','hi',kind='chat');await self.core.run_once()
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'completed')
        self.assertEqual(context(self.store,job['id'])['executor'],'dialogue')
        self.computer.run_job.assert_not_called();self.software.assert_not_called()
        conv=context(self.store,job['id'])['conversation_id']
        self.assertEqual([r['content'] for r in self.p.recent('owner',conv)],['hi','hello'])
        rebuilt=AssistantCore(self.store,self.convs)
        self.assertEqual(rebuilt.projects.recent('owner',conv),self.p.recent('owner',conv))

    async def test_project_context_and_retrieval_do_not_cross(self):
        a=self.p.create('owner','A','project A');ac=self.p.select('owner',a['id'])
        self.p.append('owner',ac['id'],'a','user','secret-number 123')
        b=self.p.create('owner','B');bc=self.p.select('owner',b['id'])
        self.assertEqual(self.p.recent('owner',bc['id']),[])
        self.assertEqual(self.p.search('owner',b['id'],'secret-number')['records'],[])
        self.assertEqual(len(self.p.search('owner',a['id'],'secret-number')['records']),1)
        with self.assertRaises(ValueError):self.p.get('other',a['id'])
        with self.assertRaises(ValueError):self.p.bind('owner',b['id'],ac['id'])
        self.assertEqual(self.p.select('owner',a['id'])['id'],ac['id'])

    async def test_bounded_context_and_source_dedup(self):
        conv=self.convs.active('owner')['id']
        self.p.append('owner',conv,'1','user','a'*15000)
        self.p.append('owner',conv,'1','user','replacement')
        self.assertEqual(sum(len(r['content']) for r in self.p.recent('owner',conv,100)),100)
        self.assertNotIn('replacement',str(self.p.recent('owner',conv)))

    async def test_software_route_with_real_receipt_before_answer(self):
        self.generate.side_effect=['{"route":"software","reply":""}','查到了']
        job=self.core.submit('owner','1','回忆项目约定',kind='chat');await self.core.run_once()
        self.software.assert_awaited_once();self.computer.run_job.assert_not_called()
        self.assertEqual(self.store.get(job['id'],'owner')['summary'],'查到了')

    async def test_software_unknown_never_computer_fallback(self):
        self.generate.return_value='{"route":"software","reply":""}'
        self.software.return_value={'success':False,'uncertain':True}
        job=self.core.submit('owner','1','操作',kind='chat');await self.core.run_once();await self.core.run_once()
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'interrupted')
        self.software.assert_awaited_once();self.computer.run_job.assert_not_called()

    async def test_long_term_intent_saves_goal_without_executing_computer_work(self):
        from bluefish_agent.goals import Goals
        goals=Goals(self.core)
        self.dialogue.create_goal=lambda j:goals.create(j['scope'],j['task'],context(self.store,j['id'])['conversation_id'],request_key=j['id'])
        self.generate.return_value='{"route":"goal","reply":""}'
        job=self.core.submit('owner','goal-message','持续三天帮我整理项目材料',kind='chat')
        await self.core.run_once();self.computer.run_job.assert_not_called();self.software.assert_not_called()
        self.assertEqual(len(goals.list('owner')),1);self.assertEqual(goals.list('owner')[0]['state'],'draft')
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'completed')

    async def test_computer_delegation_retains_original_request(self):
        self.generate.return_value='{"route":"computer","reply":""}'
        async def perform(job):
            self.assertEqual(job['task'],'write a file')
            self.store.finish(job['id'],'completed','file verified')
        self.computer.run_job.side_effect=perform
        job=self.core.submit('owner','1','write a file',kind='chat');await self.core.run_once()
        self.computer.run_job.assert_awaited_once();self.software.assert_not_called()
        self.assertEqual(self.p.decision(job['id'])['route'],'computer')

    async def test_cancel_during_planning_prevents_dispatch(self):
        job=self.core.submit('owner','1','操作',kind='chat')
        async def generate(messages):
            self.store.cancel(job['id'],'owner');return '{"route":"software","reply":""}'
        self.generate.side_effect=generate
        await self.core.run_once();self.software.assert_not_called()
        self.assertEqual(self.store.get(job['id'],'owner')['state'],'cancelled')

    async def test_invalid_route_repaired_before_any_effect(self):
        self.generate.side_effect=['{"route":"run_shell","reply":""}','{"route":"reply","reply":"请说明目标"}']
        job=self.core.submit('owner','1','test',kind='chat');await self.core.run_once()
        self.assertEqual(self.generate.await_count,2);self.software.assert_not_called();self.computer.run_job.assert_not_called()
        self.assertEqual(self.store.get(job['id'],'owner')['summary'],'请说明目标')

    def test_routes_cannot_inject_arguments_or_claim_software_success(self):
        for value in [{'route':'software','reply':'done'}, {'route':'reply','reply':'yes','command':'bad'}, {'route':'bad','reply':''}]:
            with self.assertRaises(InvalidOutput):validate_decision(json.dumps(value))
