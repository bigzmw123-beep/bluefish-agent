import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from bluefish_agent.teleagent_inbox import PersonalInbox
from bluefish_agent.teleagent_mcp import dispatch
from bluefish_agent.feishu_reader import ReadError


class InboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.sent=[]
        cli=SimpleNamespace(account=lambda:("account-a","本人"))
        sender=SimpleNamespace(send=lambda *args:self.sent.append(args) or {"message_id":"om_reply"})
        self.inbox=PersonalInbox(SimpleNamespace(root=Path(self.tmp.name),cli=cli),sender)
        self.sub={"peer":"ou_peer","chat":"oc_original","since":100}
    def message(self,**overrides):
        return {"message_id":"om_task","sender":{"id":"ou_peer"},"create_time":"200","msg_type":"text","content":"/任务 整理学习计划",**overrides}
    def add(self):
        self.inbox.ingest("account-a",self.sub,[self.message()])
        with self.inbox.db() as db:return db.execute("SELECT task_id FROM tasks").fetchone()[0]
    def test_history_self_and_normal_chat_not_tasks(self):
        for msg in (self.message(create_time="50"),self.message(sender={"id":"ou_self"}),self.message(content="你好")):
            self.assertEqual(self.inbox.ingest("account-a",self.sub,[msg]),0)
    def test_duplicate_receipt_does_not_create_second_task(self):
        self.add()
        self.assertEqual(self.inbox.ingest("account-a",self.sub,[self.message()]),0)
    def test_claim_once_reply_to_original_sender(self):
        task=self.add();claim=self.inbox.claim(task)
        with self.assertRaises(ReadError):self.inbox.claim(task)
        self.inbox.complete(task,claim['claim_token'],'已整理')
        self.inbox.complete(task,claim['claim_token'],'已整理')
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.sent[0][0],'ou_peer')
    def test_wrong_claim_or_account_cannot_reply(self):
        task=self.add();claim=self.inbox.claim(task)
        with self.assertRaises(ReadError):self.inbox.complete(task,'wrong','结果')
        self.inbox.reader.cli.account=lambda:('account-b','其他成员')
        with self.assertRaises(ReadError):self.inbox.complete(task,claim['claim_token'],'结果')
        self.assertEqual(self.sent,[])
    def test_mcp_discovery_does_not_execute_or_send(self):
        self.assertEqual(len(dispatch(self.inbox,'tools/list',{})['tools']),4)
        self.assertEqual(self.sent,[])
