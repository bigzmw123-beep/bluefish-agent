import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock,patch

from bluefish_agent.assistant import JobStore,DshWorker
from bluefish_agent.execution_materials import get_checkpoint
from bluefish_agent.feishu_sender import FeishuSender
from bluefish_agent.feishu_reader import ReadError


class WorkerMaterialsTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_worker_process_returns_checkpoint_and_releases_executor(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);script=root/'executor.py'
            script.write_text('''import sys,json
from pathlib import Path
prompt=sys.stdin.read()
assert 'needs_materials' in prompt
assert 'outputs/' in prompt
Path('client.py').write_text('FRAMEWORK = True',encoding='utf-8')
Path('outputs').mkdir()
Path('outputs/result.json').write_text(json.dumps({'status':'needs_materials','completed':False,'summary':'framework saved','material_request':{'description':'V2.0 API','must_include':['auth'],'resume_at':'implement auth'}}))
print(json.dumps({'type':'status','phase':'turn_end','reason':{'kind':'completed'}}))
''',encoding='utf-8')
            store=JobStore(root/'store');job=store.create('scope','needs-materials','编写接口客户端',origin='feishu');store.claim()
            worker=DshWorker(store,[sys.executable,str(script)],lambda:dict(os.environ),root/'workspaces',root/'patch.yml',timeout=15,task_preamble='Feishu execution policy')
            with patch('bluefish_agent.assistant.prepare_workspace',new=AsyncMock()):await worker.run_job(job)
            self.assertEqual(store.get(job['id'],'scope')['state'],'partial')
            saved=get_checkpoint(store,job['id']);self.assertEqual(saved['need']['resume_at'],'implement auth')
            self.assertEqual(saved['files'][0]['path'],'client.py');self.assertIsNone(worker.process)
            store.create('scope','next-task','另一个任务');self.assertIsNotNone(store.claim())


class FileDeliveryTests(unittest.TestCase):
    def test_file_send_has_stable_idempotency_and_verified_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);file=root/'result.md';file.write_text('已验收结果',encoding='utf-8');calls=[]
            def call(*args):calls.append(args);return {'data':{'message_id':'om_file'}}
            sender=FeishuSender(SimpleNamespace(root=root,account=lambda:('acct','本人'),call=call))
            digest=hashlib.sha256(file.read_bytes()).hexdigest()
            sender.send_file('ou_peer',file,'file-request-123',digest)
            sender.send_file('ou_peer',file,'file-request-123',digest)
            self.assertEqual(len(calls),1);self.assertIn('--file',calls[0]);self.assertNotIn('--text',calls[0])
            self.assertEqual(calls[0][calls[0].index('--idempotency-key')+1],'file-request-123')
            with self.assertRaises(ReadError):sender.send_file('ou_peer',file,'file-request-456','0'*64)
            self.assertEqual(len(calls),1)
