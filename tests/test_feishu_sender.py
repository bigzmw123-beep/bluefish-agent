import tempfile
from pathlib import Path
import unittest
from bluefish_agent.feishu_sender import FeishuSender
from bluefish_agent.feishu_reader import ReadError


class CLI:
    def __init__(self, root):
        self.root, self.calls, self.fail = root, [], False
    def account(self):
        return "account", "测试成员"
    def call(self, *args):
        self.calls.append(args)
        if self.fail:
            raise ReadError("超时")
        return {"data": {"message_id": "om_test"}}


class SenderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cli = CLI(Path(self.tmp.name))
        self.sender = FeishuSender(self.cli)
    def test_duplicate_request_returns_receipt_without_sending_again(self):
        a = self.sender.send("ou_test", "你好", "test_request_01")
        b = self.sender.send("ou_test", "你好", "test_request_01")
        self.assertEqual(a,b)
        self.assertEqual(len(self.cli.calls),1)
    def test_same_request_different_content_rejected(self):
        self.sender.send("ou_test", "你好", "test_request_01")
        with self.assertRaises(ReadError):
            self.sender.send("ou_test", "其他", "test_request_01")
    def test_uncertain_send_not_replayed(self):
        self.cli.fail = True
        for _ in range(2):
            with self.assertRaises(ReadError):
                self.sender.send("ou_test", "你好", "test_request_01")
        self.assertEqual(len(self.cli.calls),1)
    def test_input_validation_precedes_sending(self):
        with self.assertRaises(ReadError):
            self.sender.send("林小舟", "你好", "test_request_01")
        self.assertEqual(self.cli.calls,[])
