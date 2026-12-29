"""Fixed resource operations under the signed-in user's identity, never arbitrary API paths."""

import json
import re
from urllib.parse import urlparse
from ...feishu_reader import ReadError


def document_target(url):
    parsed = urlparse(url)
    host = parsed.hostname or ""
    match = re.fullmatch(r"/(docx|wiki)/([A-Za-z0-9_-]+)/?", parsed.path)
    if (
        parsed.scheme != "https"
        or not any(host == d or host.endswith("." + d) for d in ("feishu.cn", "larksuite.com"))
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or not match
    ):
        raise ReadError("仅支持飞书文档或知识库文档链接")
    return match[1], match[2]


class ResourceAPI:
    def __init__(self, cli):
        self.cli = cli

    def target(self, url):
        kind, token = document_target(url)
        if kind == "wiki":
            result = self.cli._execute(
                ("wiki", "+node-get", "--as", "user", "--node-token", url, "--format", "json")
            )
            payload = result.get("data", {})
            node = payload.get("node", payload)
            kind, token = node.get("obj_type"), node.get("obj_token")
        if (
            kind != "docx"
            or not isinstance(token, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", token)
        ):
            raise ReadError("当前仅支持实际文档权限，不修改知识库或子页面权限")
        return kind, token

    def can(self, url, action="view"):
        if action not in ("view", "share", "edit"):
            raise ValueError("unsupported permission")
        kind, token = self.target(url)
        return (
            self.cli._execute(
                (
                    "drive",
                    "permission.members",
                    "auth",
                    "--as",
                    "user",
                    "--token",
                    token,
                    "--type",
                    kind,
                    "--action",
                    action,
                    "--format",
                    "json",
                )
            )
            .get("data", {})
            .get("auth_result")
            is True
        )

    def members(self, url):
        kind, token = self.target(url)
        result = self.cli._execute(
            (
                "drive",
                "+member-list",
                "--as",
                "user",
                "--token",
                token,
                "--type",
                kind,
                "--format",
                "json",
            )
        )
        return result.get("data", {}).get("members", [])

    def apply_view(self, url):
        kind, token = self.target(url)
        return self.cli._execute(
            (
                "drive",
                "+apply-permission",
                "--as",
                "user",
                "--token",
                token,
                "--type",
                kind,
                "--perm",
                "view",
                "--remark",
                "个人助理为当前任务申请只读访问",
                "--format",
                "json",
            )
        )

    def grant_view(self, url, peer):
        if not re.fullmatch(r"ou_[A-Za-z0-9_-]+", peer):
            raise ReadError("必须是指定成员标识")
        kind, token = self.target(url)
        # The caller has already checked explicit per-file business grants and share ACL.
        return self.cli._execute(
            (
                "drive",
                "+member-add",
                "--as",
                "user",
                "--token",
                token,
                "--type",
                kind,
                "--member-type",
                "openid",
                "--member-id",
                peer,
                "--perm",
                "view",
                "--yes",
                "--format",
                "json",
            )
        )

    def apply_edit(self, url):
        kind, token = self.target(url)
        return self.cli._execute(
            (
                "drive",
                "+apply-permission",
                "--as",
                "user",
                "--token",
                token,
                "--type",
                kind,
                "--perm",
                "edit",
                "--remark",
                "账号本人已明确交办编辑任务，申请该文档编辑权限",
                "--format",
                "json",
            )
        )

    def catalog_page(self, kind, space="", parent="", page=""):
        if kind == "spaces":
            path = "/open-apis/wiki/v2/spaces"
            params = {"page_size": 50}
        else:
            if not re.fullmatch(r"[A-Za-z0-9_-]+", space):
                raise ReadError("知识库标识无效")
            path = "/open-apis/wiki/v2/spaces/" + space + "/nodes"
            params = {"page_size": 50}
            if parent:
                params["parent_node_token"] = parent
        if page:
            params["page_token"] = page
        return self.cli._execute(
            ("api", "GET", path, "--as", "user", "--params", json.dumps(params), "--format", "json")
        ).get("data", {})
