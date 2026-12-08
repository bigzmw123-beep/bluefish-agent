import tempfile,unittest,hashlib
from pathlib import Path
from bluefish_agent.assistant import JobStore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.task_boundary import TaskBoundary
from bluefish_agent.task_archive import TaskArchive
from bluefish_agent.execution_context import assemble
from bluefish_agent.task_context import context

class DecoupledTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.store=JobStore(self.root/'data');self.conv=Conversations(self.store,self.root/'work');self.core=AssistantCore(self.store,self.conv);self.core.register('dsh_desktop',object());self.boundary=TaskBoundary(self.core.projects)
    def test_new_task_and_multiturn_followup_are_distinct_from_project_executor(self):
        normal=self.core.submit('o','n','normal');fresh=self.core.submit('o','f','新任务：write file')
        a=self.boundary.conversation(normal);b=self.boundary.conversation(fresh)
        self.assertNotEqual(a['id'],b['id']);self.assertEqual(b['id'],self.boundary.conversation(fresh)['id'])
        self.store.claim();self.store.finish(normal['id'],'completed','done');self.store.claim();self.store.finish(fresh['id'],'completed','done')
        child=self.core.submit('o','c','续办 '+fresh['id']+'：revise');self.store.claim();self.store.finish(child['id'],'completed','done')
        grandchild=self.core.submit('o','g','续办 '+child['id']+'：revise again')
        self.assertEqual(b['id'],self.boundary.conversation(grandchild)['id'])
        self.assertNotIn(b['id'],[r['id'] for r in self.core.projects.board_conversations()])
    def test_retry_never_duplicates_unknown_execution_and_redo_is_explicit(self):
        j=self.core.submit('o','a','normal');self.assertEqual(j['id'],self.core.submit('o','r','重试 '+j['id'])['id'])
        self.store.claim();self.store.finish(j['id'],'interrupted',error='unknown')
        with self.assertRaises(ValueError):self.core.submit('o','r2','重试 '+j['id'])
        redo=self.core.submit('o','new','重做 '+j['id']);self.assertNotEqual(redo['id'],j['id']);self.assertEqual(context(self.store,redo['id'])['parent_id'],j['id'])
        with self.assertRaises(ValueError):self.core.submit('other','bad','续办 '+j['id']+'：edit')
    def test_archive_is_scoped_hash_verified_and_searchable_after_restart(self):
        j=self.core.submit('o','a','design');self.store.claim();out=self.root/'work'/j['id']/'outputs/design.md';out.parent.mkdir(parents=True);out.write_text('异常恢复采用检查点，避免重复执行','utf-8');raw=out.read_bytes()
        self.store.finish(j['id'],'completed','done',artifacts=[{'name':'design.md','relative_path':'outputs/design.md','sha256':hashlib.sha256(raw).hexdigest(),'bytes':len(raw)}]);j=self.store.get(j['id'],'o');archive=TaskArchive(self.store,self.root/'work');archive.index(j);p=context(self.store,j['id'])['project_id']
        self.assertEqual(len(TaskArchive(self.store,self.root/'work').search('o',p,'异常恢复')),1);self.assertEqual(archive.search('other',p,'异常恢复'),[])
        out.write_text('changed','utf-8');self.assertEqual(archive.search('o',p,'异常恢复'),[])
    def test_context_packet_is_measured_and_bounded(self):
        packet=assemble('write file','brief','','outputs/abc',[])
        self.assertEqual(packet['characters'],len(packet['text']));self.assertNotIn('人格',packet['text'])
        with self.assertRaises(ValueError):assemble('x'*19000,'','','out',[])
    def test_optional_completion_failure_does_not_break_execution_queue(self):
        import asyncio
        class BrokenCompletion:
            def record(self,job,final):raise RuntimeError('consumer unavailable')
        store=self.store
        class Executor:
            async def run_job(self,job):store.finish(job['id'],'completed','done')
        core=AssistantCore(self.store,self.conv,completion=BrokenCompletion());core.register('dsh_desktop',Executor())
        jobs=[core.submit('o',str(i),'task') for i in range(2)]
        for _ in jobs:self.assertTrue(asyncio.run(core.run_once()))
        self.assertTrue(all(self.store.get(j['id'],'o')['state']=='completed' for j in jobs))
