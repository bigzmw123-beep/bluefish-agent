import json,tempfile,unittest
from pathlib import Path
from bluefish_agent.assistant import JobStore
from bluefish_agent.computer_workflows import Workflows,detect

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.store=JobStore(self.root/'data');self.w=Workflows(self.store);self.out=self.root/'outputs';self.out.mkdir()
    def run_for(self,text):
        j=self.store.create('owner',text,text,project_id='p');return j,self.w.prepare(j)
    def write(self,name,value):
        (self.out/name).write_text(json.dumps(value,ensure_ascii=False) if isinstance(value,dict) else value,'utf-8')
    def test_selection_and_nonexecution(self):
        self.assertEqual(detect('调研长期记忆'),'research');self.assertEqual(detect('给项目做详细设计'),'design')
        self.assertEqual(detect('按设计实现第一版'),'implementation');self.assertEqual(detect('继续完善','design'),'design')
        self.assertEqual(detect('不用执行，只回答设计是什么'),'')
        self.assertEqual(detect('基于刚才的调研做详细设计'),'design')
        self.assertEqual(detect('基于刚才的调研做详细设计：开发一个CLI'),'design')
        self.assertEqual(detect('按刚才详细设计实现工具'),'implementation')
        self.assertEqual(detect('调研不同系统的详细设计方式'),'research')
        self.assertEqual(detect('新任务：生成brief.md。不要联网，不写代码。'),'')
        self.assertEqual(detect('调研存储方案，不写代码'),'research')
    def test_semantic_route_accepts_only_computer_workflow(self):
        from bluefish_agent.dialogue import validate_decision
        from bluefish_agent.validation import InvalidOutput
        self.assertEqual(validate_decision('{"route":"computer","reply":"","workflow":"research"}')['workflow'],'research')
        with self.assertRaises(InvalidOutput):validate_decision('{"route":"software","reply":"","workflow":"research"}')
        with self.assertRaises(InvalidOutput):validate_decision('{"route":"computer","reply":"","workflow":"unknown"}')
    def test_idempotence_and_scope_after_rebuild(self):
        j,r=self.run_for('调研测试');self.assertEqual(r,self.w.prepare(j));self.assertIsNone(self.w.get(j['id'],'stranger'))
        self.assertEqual(Workflows(self.store).get(j['id'],'owner')['kind'],'research')
    def test_research_requires_source_link_and_report_reference(self):
        j,r=self.run_for('调研测试');self.write('research.md','结论 [S1]')
        self.write('sources.json',{'sources':[{'id':'S1','type':'web','locator':'https://docs.python.org/3/library/csv.html','accessed_at':'2026-12-07','excerpt':'csv','claims':['支持CSV读取']} ]})
        self.assertTrue(all(c['passed'] for c in self.w.evaluate(r,self.out)))
        self.write('research.md','没有引用');self.assertFalse(all(c['passed'] for c in self.w.evaluate(r,self.out)))
    def test_design_rejects_forward_dependencies(self):
        j,r=self.run_for('详细设计');self.write('design.md','明确设计')
        self.write('tasks.json',{'tasks':[{'id':'T1','title':'实现','depends':['T2'],'requirements':['R1'],'acceptance':['给定输入返回结果']}]})
        self.assertFalse(all(c['passed'] for c in self.w.evaluate(r,self.out)))
    def test_implementation_needs_code_and_logs_confined_to_output(self):
        j,r=self.run_for('实现工具');self.write('delivery.md','交付');self.write('app.py','print(1)');self.write('test.log','1')
        receipt={'implemented_files':['app.py'],'checks':[{'requirement':'打印1','command':'python app.py','exit_code':0,'passed':True,'evidence_file':'test.log'}],'remaining':[]}
        self.write('acceptance.json',receipt);self.assertTrue(all(c['passed'] for c in self.w.evaluate(r,self.out)))
        receipt['checks'][0].update(exit_code=1,expected_exit_code=1)
        self.write('acceptance.json',receipt);self.assertTrue(all(c['passed'] for c in self.w.evaluate(r,self.out)))
        receipt['checks'][0]['exit_code']=2
        self.write('acceptance.json',receipt);self.assertFalse(all(c['passed'] for c in self.w.evaluate(r,self.out)))
        receipt['checks'][0]['evidence_file']='../outside';self.write('acceptance.json',receipt)
        self.assertFalse(all(c['passed'] for c in self.w.evaluate(r,self.out)))
    def test_terminal_failure_is_preserved_without_replay(self):
        j,r=self.run_for('调研测试');self.store.claim();self.store.finish(j['id'],'interrupted',error='unknown outcome')
        finished=self.w.finish(j,self.out);self.assertEqual(finished['state'],'interrupted')
        self.assertTrue(all(s['state']=='unverified' for s in finished['data']['stages']))
    def test_delivery_limit_does_not_hide_code_behind_temporary_fixtures(self):
        from bluefish_agent.assistant import artifacts_in
        for i in range(25):self.write(f'a{i:02}.csv','x')
        self.write('z_app.py','print(1)');self.write('delivery.md','交付');self.write('acceptance.json',{})
        files=artifacts_in(self.root,priority=['delivery.md','acceptance.json'])
        self.assertEqual(len(files),20)
        self.assertTrue({'z_app.py','delivery.md','acceptance.json'}<={f['name'] for f in files})
