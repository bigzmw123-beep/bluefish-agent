"""File-scoped permission requests, business consent and platform ACL are distinct."""

import hashlib
import json
import time
from urllib.parse import urlsplit, urlunsplit
from ...feishu_reader import APIError, ReadError


def failure_kind(error):
    if isinstance(error, APIError):
        if error.scopes:
            return "missing_api_scope"
        if error.code in ("404", "410") or error.subtype in (
            "not_found",
            "deleted",
            "resource_not_found",
        ):
            return "missing_resource"
        if error.code == "429":
            return "rate_limited"
        if error.code == "403" or error.subtype in ("forbidden", "permission_denied"):
            return "permission"
    return "read_failed"


class PermissionService:
    def __init__(self, inbox, api, tools):
        self.inbox, self.api, self.tools = inbox, api, tools
        with inbox.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS permission_operations(account TEXT,url TEXT,subject TEXT,operation TEXT,state TEXT,data TEXT,PRIMARY KEY(account,url,subject,operation))"
            )

    def identity(self, url):
        if callable(getattr(self.api, "target", None)):
            try:
                kind, token = self.api.target(url)
                return kind + ":" + token
            except APIError as exc:
                if exc.scopes or failure_kind(exc) != "permission":
                    raise
                # An unreadable wiki node cannot be unwrapped. Keep the validated
                # node identity for notification dedupe; do not invent a doc token.
                from .resource_api import document_target

                kind, token = document_target(url)
                return kind + ":" + token
        parsed = urlsplit(url)
        return urlunsplit(
            (parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", "")
        )

    def operation(self, account, url, subject, kind, call):
        url = self.identity(url)
        with self.inbox.db() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute(
                "SELECT state,data FROM permission_operations WHERE account=? AND url=? AND subject=? AND operation=?",
                (account, url, subject, kind),
            ).fetchone()
            if old:
                return {"state": old[0], **json.loads(old[1])}
            db.execute(
                "INSERT INTO permission_operations VALUES(?,?,?,?,?,?)",
                (account, url, subject, kind, "pending", json.dumps({"created": time.time()})),
            )
        try:
            receipt = call()
        except Exception as exc:
            # Timeout/transport failure may have applied the operation: never blindly retry.
            state = "failed" if isinstance(exc, APIError) else "unknown"
            result = {
                "error_kind": failure_kind(exc),
                "error": str(exc) if isinstance(exc, ReadError) else type(exc).__name__,
            }
        else:
            state = "submitted"
            result = {"receipt": receipt}
        with self.inbox.db() as db:
            db.execute(
                "UPDATE permission_operations SET state=?,data=? WHERE account=? AND url=? AND subject=? AND operation=?",
                (state, json.dumps(result, ensure_ascii=False), account, url, subject, kind),
            )
        return {"state": state, **result}

    def needs_read(self, account, url, data, error):
        category = failure_kind(error)
        if category in ("missing_api_scope", "missing_resource", "rate_limited"):
            return {"state": "blocked", "category": category}
        try:
            allowed = self.api.can(url, "view")
        except ReadError as exc:
            if failure_kind(exc) == "permission":
                return {
                    "state": "waiting",
                    "category": "permission",
                    "url": url,
                    "subject": self.tools.owner_id(),
                    "application_submitted": False,
                    "reason": "cannot_resolve_resource_for_application",
                }
            return {"state": "blocked", "category": failure_kind(exc)}
        if allowed:
            return {"state": "blocked", "category": category}
        outcome = self.operation(
            account, url, self.tools.owner_id(), "apply_view", lambda: self.api.apply_view(url)
        )
        return {
            "state": "waiting" if outcome["state"] == "submitted" else "blocked",
            "category": "permission",
            "operation": outcome,
            "url": url,
            "subject": self.tools.owner_id(),
        }

    def ensure_delivery(self, account, url, peer):
        if not self.tools.share_allowed(peer, [url]):
            return {"state": "consent_required", "url": url}
        if peer == self.tools.owner_id():
            return {"state": "ready", "url": url}
        try:
            members = self.api.members(url)
            if any(
                m.get("member_id") == peer
                and m.get("member_type") == "openid"
                and m.get("perm") in ("view", "edit", "full_access")
                for m in members
            ):
                return {"state": "ready", "url": url}
            if not self.api.can(url, "share"):
                return {"state": "owner_required", "url": url}
            outcome = self.operation(
                account, url, peer, "grant_view", lambda: self.api.grant_view(url, peer)
            )
            if outcome["state"] not in ("submitted", "pending", "unknown"):
                return {"state": "blocked", "url": url, "operation": outcome}
            # Verify even after a prior uncertain result, but never repeat the write.
            members = self.api.members(url)
            ready = any(
                m.get("member_id") == peer
                and m.get("member_type") == "openid"
                and m.get("perm") in ("view", "edit", "full_access")
                for m in members
            )
            return {
                "state": "ready" if ready else "owner_required",
                "url": url,
                "operation": outcome,
            }
        except ReadError as exc:
            # Documented Drive error: current identity has no sharing permission.
            if isinstance(exc, APIError) and exc.code == "1063004":
                return {"state": "owner_required", "url": url}
            return {"state": "blocked", "url": url, "category": failure_kind(exc)}

    def notify(self, account, url, subject, purpose, provider, chat, text):
        def send():
            receipt = self.inbox.sender.send(
                provider, text, self.key(account, url, subject, purpose + ":" + provider)
            )
            return {
                "provider": provider,
                "chat": receipt.get("chat_id") or chat,
                "message_id": receipt.get("message_id"),
            }

        outcome = self.operation(account, url, subject, "notify_" + purpose + ":" + provider, send)
        if outcome["state"] != "submitted":
            raise ReadError("授权通知发送失败或结果未知，需核对后继续")
        return outcome.get("receipt", {})

    @staticmethod
    def key(account, url, peer, kind):
        return "acl-" + hashlib.sha256((account + url + peer + kind).encode()).hexdigest()[:32]
