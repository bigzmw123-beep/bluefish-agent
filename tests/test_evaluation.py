import asyncio,hashlib,importlib.util,json,tempfile,unittest
import sys
from pathlib import Path
from bluefish_agent.evidence import evidence_metadata
from bluefish_agent.relevance import screen
from bluefish_agent.soak import run,rss_bytes
from bluefish_agent.adapters.legacy_library import bounded_result,Library
from bluefish_agent.benchmark_status import read as read_benchmarks

ROOT=Path(__file__).resolve().parents[1]
def load(name):
    if str(ROOT/'benchmarks') not in sys.path:sys.path.insert(0,str(ROOT/'benchmarks'))
    spec=importlib.util.spec_from_file_location(name,ROOT/'benchmarks'/(name+'.py'));module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module

class EvaluationTests(unittest.TestCase):
    def test_calibration_does_not_read_test_labels(self):
        module=load('calibrate')
        dev=[{'split':'dev','expected':['a'],'hybrid':['a'],'scores':{'a':.8}},{'split':'dev','expected':[],'hybrid':['b'],'scores':{'b':.6}}]
        first=module.calibrate({'dataset_sha256':'x','candidate_scores':dev})
        second=module.calibrate({'dataset_sha256':'x','candidate_scores':dev+[{'split':'test','expected':object()}]})
        self.assertEqual(first,second);self.assertGreater(first['selected']['minimum'],.6)
    def test_gate_does_not_treat_fusion_score_as_confidence(self):
        self.assertEqual(screen([{'id':'bad','fusion_score':1,'similarity':.3}]),[])
    def test_answer_schema_requires_explicit_abstention(self):
        module=load('run_agent')
        with self.assertRaises(ValueError):module.parse('{"source_ids":[]}')
        self.assertIsNone(module.parse('{"answer":null,"source_ids":[]}')['answer'])
    def test_tool_fixture_and_non_execution_boundary(self):
        module=load('run_tools');self.assertEqual(len(module.fixture()['cases']),100)
        raw=(ROOT/'benchmarks/tools-v1.json').read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),(ROOT/'benchmarks/tools-v1.sha256').read_text().strip())
        self.assertEqual(json.loads(raw),module.fixture())
        with self.assertRaises(ValueError):module.parse_plan('{"decision":"deny","calls":[{"operation":"x","arguments":{}}]}')
        self.assertEqual(module.parse_plan('{"decision":"clarify","calls":[]}')['calls'],[])
    def test_evidence_contract_survives_bounding(self):
        result=evidence_metadata({'success':True,'sources':[{'source':'test','records':[{'text':'x'*3000}]}]})
        bounded=bounded_result(result,600)
        self.assertEqual(bounded['evidence_status'],'retrieved_candidates_not_verified_answer')
        self.assertTrue(bounded['truncated']);self.assertIn('不代表',bounded['note'])
    def test_source_registry_returns_evidence_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            library=Library(directory,None);library.games=lambda *a:[{'text':'合成记录'}]
            result=library.search('owner','games','复盘')
            self.assertEqual(result['evidence_status'],'retrieved_candidates_not_verified_answer')
    def test_frozen_v2_family_split(self):
        data=json.loads((ROOT/'benchmarks/memory-v2.json').read_text('utf-8'));cases=data['questions']
        self.assertEqual(len(cases),500)
        self.assertFalse({c['family'] for c in cases if c['split']=='dev'} & {c['family'] for c in cases if c['split']=='test'})
    def test_all_grounding_fixture_byte_hashes_match(self):
        for path in (ROOT/'benchmarks').glob('grounding-v*.json'):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(),path.with_suffix('.sha256').read_text().strip())
    def test_stale_heartbeat_is_not_shown_as_running(self):
        with tempfile.TemporaryDirectory() as directory:
            folder=Path(directory)/'soak';folder.mkdir()
            (folder/'status.json').write_text(json.dumps({'state':'running','updated_utc':'2000-01-01T00:00:00+00:00'}))
            self.assertEqual(read_benchmarks(directory)['soak']['state'],'unresponsive')

class SoakTests(unittest.IsolatedAsyncioTestCase):
    async def test_short_run_cannot_claim_72_hours(self):
        with tempfile.TemporaryDirectory() as directory:
            report=await run(directory,.02,.01)
            self.assertEqual(report['state'],'completed');self.assertFalse(report['qualifies_72h_continuous_synthetic']);self.assertEqual(report['duplicate_side_effects'],0)
            self.assertFalse((Path(directory)/'running.lock').exists())
    async def test_stop_before_first_task(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory)/'stop.request').write_text('stop');report=await run(directory,1,.1)
            self.assertEqual(report['state'],'stopped');self.assertEqual(report['tasks_completed'],0)
