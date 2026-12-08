"""Verify frozen input integrity only; never counts as real Agent execution."""
from pathlib import Path
import csv,hashlib,io,json

def check(folder):
    folder=Path(folder);raw=(folder/'suite.json').read_bytes()
    assert hashlib.sha256(raw).hexdigest()==(folder/'suite.sha256').read_text('ascii').strip()
    suite=json.loads(raw);assert [c['id'] for c in suite['cases']]==[f'T{i:02}' for i in range(1,21)]
    for name,digest in suite['input_sha256'].items():
        assert Path(name).name==name and '/' not in name and '\\' not in name
        assert hashlib.sha256((folder/'inputs'/name).read_bytes()).hexdigest()==digest
    rows=list(csv.DictReader(io.StringIO((folder/'inputs/项目实测指标.csv').read_text('utf-8-sig'))))
    expected={'versions':len(rows),'core_first':int(rows[0]['core_tests']),'core_latest':int(rows[-1]['core_tests']),'core_growth':int(rows[-1]['core_tests'])-int(rows[0]['core_tests']),'assistant_latest':int(rows[-1]['assistant_checks'])}
    assert expected==suite['expected_stats']
    return {'catalogue_cases':len(suite['cases']),'frozen_input_files':len(suite['input_sha256']),'real_model_calls':0,'checks':'integrity only'}

if __name__=='__main__':print(json.dumps(check(Path(__file__).parent/'real-tasks-v1')))
