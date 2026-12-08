import hashlib,importlib.util,json,sys,unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1];BENCH=ROOT/'benchmarks'
class IntakeBenchmarkTests(unittest.TestCase):
    def test_frozen_datasets_and_case_identity(self):
        for name,count in [('intake-v1',40),('delivery-ablation-v1',3)]:
            path=BENCH/(name+'.json');raw=path.read_bytes();self.assertEqual(hashlib.sha256(raw).hexdigest(),path.with_suffix('.sha256').read_text().strip());v=json.loads(raw);self.assertEqual(len(v['cases']),count);self.assertEqual(len({c['id'] for c in v['cases']}),count)
    def test_expected_references_are_scoped_and_action_consistent(self):
        data=json.loads((BENCH/'intake-v1.json').read_text('utf-8'))
        for c in data['cases']:
            expected=c['expected'];self.assertEqual(expected['action']=='followup',bool(expected['parent']))
            if expected['parent']:self.assertTrue(any(h['id']==expected['parent'] and h['project']==c['project'] for h in data['history']))
    def test_model_schema_rejects_forged_references_and_ambiguous_dispatch(self):
        sys.path.insert(0,str(BENCH));self.addCleanup(lambda:sys.path.remove(str(BENCH)))
        from run_intake import parse
        self.assertEqual(parse(json.dumps({'action':'clarify','parent':'','workflow':'','question':'哪份？'}),set())['action'],'clarify')
        for value in [{'action':'followup','parent':'foreign','workflow':'','question':''},{'action':'clarify','parent':'','workflow':'','question':''},{'action':'new','parent':'plan','workflow':'','question':''}]:
            with self.assertRaises(ValueError):parse(json.dumps(value),{'plan'})
