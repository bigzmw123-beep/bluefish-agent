import json
from pathlib import Path
import tempfile
import shutil
import unittest

from bluefish_agent.feishu_documents import FeishuDocuments
from bluefish_agent.feishu_reader import ReadError


class FakeCLI:
    def __init__(self):
        self.user = "member-a"
        self.calls = []
        self.response = {"ok": True, "identity": "user", "data": {
            "document": {"content": "正文", "reference_map": {"comments": {"c1": "comment"}}}}}

    def account(self):
        return self.user, "成员"

    def call(self, *args):
        self.calls.append(args)
        return self.response


class DocumentsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cli = FakeCLI()
        self.docs = FeishuDocuments(self.cli, Path(self.tmp.name))

    def test_preserves_full_response_and_separates_members(self):
        first = self.docs.fetch("https://example.feishu.cn/docx/Abc123")
        saved = json.loads(Path(first["path"]).read_text(encoding="utf-8"))
        self.assertIn("reference_map", saved["data"]["document"])
        self.cli.user = "member-b"
        second = self.docs.fetch("https://example.feishu.cn/docx/Abc123")
        self.assertNotEqual(first["path"], second["path"])

    def test_outline_has_explicit_user_identity(self):
        self.docs.fetch("https://example.feishu.cn/wiki/Abc123", True)
        self.assertIn("outline", self.cli.calls[0])
        self.assertEqual(self.cli.calls[0][2:4], ("--as", "user"))

    def test_rejects_untrusted_hosts_and_wrong_resource_types(self):
        for url in ("http://example.feishu.cn/docx/a", "https://feishu.cn.evil.com/docx/a",
                    "https://user:pass@example.feishu.cn/docx/a", "https://example.feishu.cn/base/a"):
            with self.assertRaises(ReadError):
                self.docs.fetch(url)
        self.assertEqual(self.cli.calls, [])

    def test_permission_error_does_not_save(self):
        def denied(*args):
            raise ReadError("权限不足")
        self.cli.call = denied
        with self.assertRaises(ReadError):
            self.docs.fetch("https://example.feishu.cn/docx/a")
        self.assertFalse(self.docs.root.exists())

    def test_account_switch_discards_snapshot(self):
        def switched(*args):
            self.cli.user = "another-member"
            return self.cli.response
        self.cli.call = switched
        with self.assertRaises(ReadError):
            self.docs.fetch("https://example.feishu.cn/docx/a")
        self.assertFalse(self.docs.root.exists())

    def test_deep_runtime_path_snapshot_round_trip(self):
        deep = (Path(self.tmp.name) / ("runtime-" + "a" * 50)
                / ("profile-" + "b" * 50) / ("channel-" + "c" * 50))
        docs = FeishuDocuments(self.cli, deep)
        url = "https://example.feishu.cn/docx/LongPath123"
        snapshot = Path(docs.fetch(url)["path"])
        # Compare only the short temp roots by identity. Reopening the full
        # unprefixed path through a Windows alias can exceed MAX_PATH.
        expected = deep.relative_to(self.tmp.name) / "documents" / self.cli.user
        actual_root = snapshot.parents[len(expected.parts)]
        self.assertTrue(actual_root.samefile(self.tmp.name))
        self.assertEqual(snapshot.parent.relative_to(actual_root), expected)
        self.addCleanup(shutil.rmtree, actual_root / expected.parts[0])
        self.assertTrue(snapshot.is_file())
        self.assertEqual(json.loads(snapshot.read_text(encoding="utf-8"))["source_url"], url)
