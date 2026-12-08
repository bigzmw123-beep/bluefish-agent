import unittest,tempfile,json
from pathlib import Path
from bluefish_agent.assistant import JobStore
from bluefish_agent.task_intake import candidates,resolve,compact

class IntakeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.store=JobStore(Path(self.tmp.name))
    def artifact(self,key,scope='owner',project='p',kind='task'):
        j=self.store.create(scope,key,'整理学习计划',kind=kind,project_id=project)
        self.store.claim();self.store.finish(j['id'],'completed','已整理三天学习计划，包含每日练习。\n检查：internal details',artifacts=[{'name':'plan.md','relative_path':'outputs/plan.md','sha256':'x','bytes':1}])
        return j
    async def test_scoped_candidates_include_natural_chat_file_tasks(self):
        good=self.artifact('one',kind='chat');self.artifact('other',project='other');self.artifact('stranger',scope='stranger')
        self.assertEqual([x['id'] for x in candidates(self.store,'owner','p')],[good['id']])
    async def test_semantic_parent_validated_and_ambiguity_does_not_dispatch(self):
        j=self.artifact('one')
        async def generate(messages):return json.dumps({'parent_id':j['id'],'question':''})
        self.assertEqual((await resolve(self.store,'owner','p','把学习计划改成五天',generate))['parent_id'],j['id'])
        async def ambiguous(messages):return json.dumps({'parent_id':'','question':'你想改学习计划还是周报？'})
        self.assertTrue((await resolve(self.store,'owner','p','改一下',ambiguous))['question'])
        async def forged(messages):return json.dumps({'parent_id':'foreign','question':''})
        with self.assertRaises(Exception):await resolve(self.store,'owner','p','改一下',forged)
    async def test_empty_followup_asks_and_compact_does_not_expose_details(self):
        result=await resolve(self.store,'owner','p','继续',None,force=True)
        self.assertTrue(result['question'])
        j=self.artifact('one');output=compact(self.store.get(j['id'],'owner'))
        self.assertEqual(await resolve(self.store,'owner','p','重试 '+j['id'],None),{'parent_id':'','question':''})
        self.assertIn('plan.md',output);self.assertNotIn('internal',output);self.assertNotIn(j['id'],output)
        self.assertIn('每日练习',output)
