import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace
from bluefish_agent.feishu_reader import FeishuReader, LarkCLI, ReadError, resource_keys


class FakeCLI:
    def __init__(self, root):
        self.root = root
        self.identity = "account-a"
        self.responses = []
        self.calls = []
        self.failure = False

    def account(self):
        return self.identity, "测试用户"

    def call(self, *args):
        self.calls.append(args)
        if self.failure:
            raise ReadError("权限不足")
        if args[1] == "+messages-resources-download":
            (self.root / args[args.index("--output") + 1]).write_bytes(b"test attachment")
            return {"ok": True, "identity": "user", "data": {}}
        value = self.responses.pop(0)
        if isinstance(value, Exception):
            raise value
        return {"ok": True, "identity": "user", "data": value}


class ReaderTests(unittest.TestCase):
    def test_native_message_page_keeps_parent_reference(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            cli=LarkCLI(Path(tmp)/'cli.exe',Path(tmp))
            response={'data':{'items':[{'message_id':'om_reply','parent_id':'om_question','body':{'content':'{"text":"资料"}'}}],'has_more':False}}
            with patch.object(cli,'_execute',return_value=response):
                page=cli.read_chat_page('oc_test',1,2)
            self.assertEqual(page['messages'][0]['parent_id'],'om_question')
            self.assertIn('资料',page['messages'][0]['content'])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cli = FakeCLI(self.root)
        self.reader = FeishuReader(self.cli, self.root)
        self.reader.add("oc_test", "测试会话")

    def page(self, mid="om_one", **extra):
        return {"messages": [{"message_id": mid, "content": "hello", **extra}], "has_more": False}

    def checkpoint(self):
        return self.reader.targets()[0]["checkpoint"]

    def test_pagination_and_atomic_checkpoint(self):
        first = self.page()
        first.update(has_more=True, page_token="next")
        self.cli.responses = [first, self.page("om_two")]
        result = self.reader.sync("oc_test", now=100000)
        self.assertEqual(result["new"], 2)
        self.assertEqual(self.checkpoint(), 100000)
        self.assertIn("next", self.cli.calls[-1])

    def test_duplicate_after_restart_and_overlap(self):
        self.cli.responses = [self.page()]
        self.reader.sync("oc_test", now=100000)
        restarted = FeishuReader(self.cli, self.root)
        self.cli.responses = [self.page()]
        self.assertEqual(restarted.sync("oc_test", now=100100)["new"], 0)
        self.assertEqual(len(restarted.messages("oc_test")), 1)
        self.assertIn("1970-01-02T03:44:40+00:00", self.cli.calls[-1])

    def test_second_page_failure_does_not_commit_partial_data(self):
        first = self.page()
        first.update(has_more=True, page_token="next")
        self.cli.responses = [first, ReadError("failed")]
        with self.assertRaises(ReadError):
            self.reader.sync("oc_test", now=100000)
        self.assertEqual(self.checkpoint(), 0)
        self.assertEqual(self.reader.messages("oc_test"), [])

    def test_repeated_cursor_fails_closed(self):
        first = self.page()
        first.update(has_more=True, page_token="same")
        self.cli.responses = [first, first]
        with self.assertRaises(ReadError):
            self.reader.sync("oc_test", now=100000)
        self.assertEqual(self.checkpoint(), 0)

    def test_account_isolation_and_explicit_targets(self):
        self.cli.identity = "account-b"
        self.assertEqual(self.reader.targets(), [])
        with self.assertRaises(ReadError):
            self.reader.sync("oc_test", now=100000)

    def test_revoked_access_keeps_checkpoint(self):
        self.cli.failure = True
        with self.assertRaises(ReadError):
            self.reader.sync("oc_test", now=100000)
        self.cli.failure = False
        self.assertEqual(self.checkpoint(), 0)

    def test_edit_and_recall_replace_content(self):
        for extra in ({}, {"content": "edited"}, {"deleted": True, "content": "secret"}):
            self.cli.responses = [self.page(**extra)]
            self.reader.sync("oc_test", now=100000)
        saved = self.reader.messages("oc_test")
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["content"], "")

    def test_attachment_pair_and_hash(self):
        self.cli.responses = [self.page(content='<file key="file_test"/>')]
        self.reader.sync("oc_test", now=100000)
        with self.assertRaises(ReadError):
            self.reader.download("oc_test", "om_other", "file", "file_test")
        result = self.reader.download("oc_test", "om_one", "file", "file_test")
        self.assertEqual(result["size"], 15)
        self.assertEqual(len(result["sha256"]), 64)
        self.assertTrue(Path(result["path"]).is_file())
        self.assertNotIn("..", self.cli.calls[-1][-3])

    def test_recalled_resources_not_downloadable(self):
        self.assertEqual(resource_keys({"deleted": True, "content": "file_test"}), [])

    def test_transport_rejects_send_and_bot_before_spawn(self):
        cli = LarkCLI(self.root / "not-present.exe", self.root)
        for args in (("im", "+messages-send"), ("im", "+chat-search", "--as", "bot")):
            with self.assertRaises(ReadError):
                cli.call(*args)

    def test_real_auth_status_contract_and_partition(self):
        cli = LarkCLI(self.root / "cli.exe", self.root)
        status = {"identity": "user", "verified": True, "appId": "cli_test",
                  "identities": {"user": {"openId": "ou_test", "userName": "测试者"}}}
        result = SimpleNamespace(returncode=0, stdout=json.dumps(status), stderr="")
        with patch("bluefish_agent.feishu_reader.subprocess.run", return_value=result) as run:
            account, name = cli.account()
            self.assertEqual(len(account), 64)
            self.assertEqual(name, "测试者")
            self.assertNotIn("shell", run.call_args.kwargs)
        status["verified"] = False
        result.stdout = json.dumps(status)
        with patch("bluefish_agent.feishu_reader.subprocess.run", return_value=result):
            with self.assertRaises(ReadError):
                cli.account()

    def test_bot_envelope_cannot_be_used_as_user(self):
        cli = LarkCLI(self.root / "cli.exe", self.root)
        result = SimpleNamespace(returncode=0, stdout=json.dumps({"ok": True, "identity": "bot", "data": {}}), stderr="")
        with patch("bluefish_agent.feishu_reader.subprocess.run", return_value=result):
            with self.assertRaises(ReadError):
                cli.call("im", "+chat-search", "--as", "user")

    def test_account_switch_during_fetch_does_not_commit(self):
        original = self.cli.call
        self.cli.responses = [self.page()]
        def switch(*args):
            value = original(*args)
            self.cli.identity = "another-account"
            return value
        self.cli.call = switch
        with self.assertRaises(ReadError):
            self.reader.sync("oc_test", now=100000)
        self.cli.identity = "account-a"
        self.assertEqual(self.checkpoint(), 0)
        self.assertEqual(self.reader.messages("oc_test"), [])

    def test_malformed_page_does_not_look_like_empty_success(self):
        self.cli.responses = [{}]
        with self.assertRaises(ReadError):
            self.reader.sync("oc_test", now=100000)
        self.assertEqual(self.checkpoint(), 0)

    def test_joined_chats_paginates_without_reading_messages(self):
        self.cli.responses = [
            {"chats": [{"chat_id": "oc_a", "name": "同事单聊"}], "has_more": True, "page_token": "next"},
            {"chats": [{"chat_id": "oc_b", "name": "工作群"}], "has_more": False}]
        rows = self.reader.joined_chats()
        self.assertEqual([r["name"] for r in rows], ["同事单聊", "工作群"])
        self.assertTrue(all(args[1] == "+chat-list" for args in self.cli.calls))

    def test_joined_chat_list_rejects_repeated_cursor(self):
        page = {"chats": [], "has_more": True, "page_token": "same"}
        self.cli.responses = [page, page]
        with self.assertRaises(ReadError):
            self.reader.joined_chats()


if __name__ == "__main__":
    unittest.main()
