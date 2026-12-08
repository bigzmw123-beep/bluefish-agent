import importlib.util,json,tempfile,unittest
from pathlib import Path
from bluefish_agent.metrics import rate,percentile,timings

class MetricsTests(unittest.TestCase):
    def test_empty_is_unknown(self):
        self.assertIsNone(rate(0,0)['rate']);self.assertIsNone(rate(0,0)['wilson_95'])
        self.assertIsNone(timings([])['p95_ms'])
    def test_small_perfect_sample_has_uncertainty(self):
        value=rate(5,5)
        self.assertEqual(value['rate'],1);self.assertLess(value['wilson_95'][0],.6)
    def test_interpolation(self):
        self.assertAlmostEqual(percentile([100,0],.95),95)
    def test_dataset_tampering_rejected(self):
        root=Path(__file__).resolve().parents[1]
        spec=importlib.util.spec_from_file_location('memory_benchmark',root/'benchmarks/run_memory.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'memory.json';path.write_text('{}');path.with_suffix('.sha256').write_text('wrong')
            with self.assertRaisesRegex(ValueError,'Golden dataset changed'):module.run(path)
