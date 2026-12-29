"""Resolve actual file owner to a current internal contact; otherwise notify owner user."""

from ...feishu_reader import ReadError
from .resource_api import document_target


class PermissionRecipient:
    def __init__(self, tools):
        self.tools = tools

    def resolve(self, url, data):
        cli = self.tools.cli
        candidate = None
        try:
            kind, _ = document_target(url)
            if kind == "wiki":
                payload = cli._execute(
                    ("wiki", "+node-get", "--as", "user", "--node-token", url, "--format", "json")
                ).get("data", {})
                candidate = payload.get("node", payload).get("owner")
            else:
                for step in data["steps"]:
                    for result in (
                        step.get("result", {}).get("results", [])
                        if step.get("tool") == "search_docs"
                        else []
                    ):
                        meta = result.get("result_meta", {})
                        if meta.get("url") == url:
                            candidate = meta.get("owner_id")
            if candidate:
                users = (
                    cli.call(
                        "contact",
                        "+search-user",
                        "--user-ids",
                        candidate,
                        "--exclude-external-users",
                        "--as",
                        "user",
                        "--format",
                        "json",
                    )
                    .get("data", {})
                    .get("users", [])
                )
                valid = [
                    u
                    for u in users
                    if u.get("open_id") == candidate and u.get("is_cross_tenant") is False
                ]
                if len(valid) == 1:
                    return {
                        "peer": candidate,
                        "chat": valid[0].get("p2p_chat_id", ""),
                        "reason": "verified_file_owner",
                    }
        except ReadError:
            pass
        return {"peer": self.tools.owner_id(), "chat": "", "reason": "fallback_to_account_owner"}
