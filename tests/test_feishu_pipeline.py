import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bluefish_agent.feishu_agent import FeishuAgent
from bluefish_agent.feishu_polling import RequestBudget, PollingCLI
from bluefish_agent.feishu_reader import LarkCLI, RateLimited


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_execution_does_not_block_second_receive_or_heartbeat(self):
        with tempfile.TemporaryDirectory() as tmp:
            calls=[];started=asyncio.Event();never=asyncio.Event()
            async def execute():
                started.set()
                await never.wait()
            async def noop():pass
            agent=FeishuAgent.__new__(FeishuAgent)
            agent.inbox=SimpleNamespace(discover=lambda:None,poll=lambda:calls.append(1) or {'new':1,'subscribed_contacts':1})
            agent.core=SimpleNamespace(run_once=execute)
            agent.dispatch_once=noop;agent.deliver_once=noop
            runner=asyncio.create_task(agent.serve(Path(tmp)))
            try:
                await asyncio.wait_for(started.wait(),1)
                await asyncio.sleep(3.2)
                self.assertGreaterEqual(len(calls),2)
                self.assertTrue(agent.status['executing'])
                status=json.loads((Path(tmp)/'status.json').read_text(encoding='utf-8'))
                self.assertIn('heartbeat',status)
            finally:
                runner.cancel()
                await asyncio.gather(runner,return_exceptions=True)


class RateTests(unittest.TestCase):
    def test_limit_error_preserves_wait_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli=LarkCLI(Path(tmp)/'cli.exe',Path(tmp))
            response=SimpleNamespace(returncode=1,stderr=json.dumps({'error':{'code':99991400,'retry_after':12}}),stdout='')
            with patch('bluefish_agent.feishu_reader.subprocess.run',return_value=response):
                with self.assertRaises(RateLimited) as caught:
                    cli.call('im','+chat-list','--as','user')
            self.assertEqual(caught.exception.retry_after,12)

    def test_account_cache_checks_local_identity_before_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli=PollingCLI(Path(tmp)/'cli.exe',Path(tmp),budget=RequestBudget())
            status={'appId':'app','identity':'user','verified':True,'identities':{'user':{'openId':'ou_a','available':True,'userName':'a'}}}
            with patch.object(cli,'call',return_value=status) as call:
                first=cli.account();second=cli.account()
                self.assertEqual(first,second)
                self.assertEqual(call.call_count,2)
                self.assertNotIn('--verify',call.call_args.args)
                status['identities']['user']['openId']='ou_b'
                self.assertNotEqual(first[0],cli.account()[0])
