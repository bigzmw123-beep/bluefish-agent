import unittest
from types import SimpleNamespace
from bluefish_agent.feishu_reader import ReadError
from bluefish_agent.business.feishu.permission_recipient import PermissionRecipient


class RecipientTests(unittest.TestCase):
    def tools(self, remote_owner="ou_author", internal=True):
        cli = SimpleNamespace(
            _execute=lambda args: {"data": {"owner": remote_owner}},
            call=lambda *a: {
                "data": {
                    "users": [
                        {
                            "open_id": remote_owner,
                            "is_cross_tenant": not internal,
                            "p2p_chat_id": "oc_author",
                        }
                    ]
                }
            },
        )
        return SimpleNamespace(cli=cli, owner_id=lambda: "ou_self")

    def test_actual_file_owner_is_notified(self):
        result = PermissionRecipient(self.tools()).resolve(
            "https://example.feishu.cn/wiki/Node", {"steps": []}
        )
        self.assertEqual(result["peer"], "ou_author")
        self.assertEqual(result["reason"], "verified_file_owner")

    def test_external_owner_falls_back_to_signed_in_user(self):
        result = PermissionRecipient(self.tools(internal=False)).resolve(
            "https://example.feishu.cn/wiki/Node", {"steps": []}
        )
        self.assertEqual(result["peer"], "ou_self")

    def test_inaccessible_owner_falls_back_to_signed_in_user(self):
        tools = self.tools()

        def denied(args):
            raise ReadError("permission denied")

        tools.cli._execute = denied
        self.assertEqual(
            PermissionRecipient(tools).resolve(
                "https://example.feishu.cn/wiki/Node", {"steps": []}
            )["peer"],
            "ou_self",
        )
