"""Task-level permission waiting; platform ACL operations live in permissions.py."""

import time
import json
from ...feishu_reader import ReadError


class PermissionWorkflow:
    def __init__(self, inbox, tools, save, report_blocked=None):
        self.inbox, self.tools, self.save = inbox, tools, save
        self.report_blocked = report_blocked or (
            lambda account, task, data, message: save(account, task, "needs_attention", data)
        )

    def refresh_notifications(self):
        account, _ = self.inbox.reader.cli.account()
        with self.inbox.db() as db:
            rows = db.execute(
                "SELECT task,data FROM agent_plans WHERE account=? AND state='waiting_permission'",
                (account,),
            ).fetchall()
        for row in rows:
            data = json.loads(row[1])
            wait = data.get("permission_wait")
            if wait:
                self.wait_permission(
                    account,
                    row[0],
                    data,
                    wait["url"],
                    wait["purpose"],
                    wait["resume_action"],
                    wait["outcome"],
                )

    def delivery_permissions(self, account, task, data, urls, action):
        for url in urls:
            if url.startswith("attachment:"):
                source = next(
                    (
                        s.get("result", {})
                        for s in data["steps"]
                        if s.get("argument") == url
                        and s.get("tool") in {"read_doc", "attachment_received"}
                    ),
                    {},
                )
                allowed = source.get("provider") == data["requester"] or self.tools.share_allowed(
                    data["requester"], [url]
                )
                if data["requester"].startswith("group:"):
                    chat = self.inbox.sender.destination_chat(data["requester"])
                    allowed = bool(chat) and (
                        source.get("provider") == data["requester"]
                        or any(
                            step.get("tool") == "group_file_input"
                            and step.get("result", {}).get("source_chat") == chat
                            and "attachment:" + step.get("result", {}).get("message_id", "") == url
                            for step in data["steps"]
                        )
                    )
                outcome = {"state": "ready" if allowed else "consent_required", "url": url}
            elif not self.tools.share_allowed(data["requester"], [url]):
                outcome = {"state": "consent_required", "url": url}
            elif not hasattr(self.tools, "permissions"):
                outcome = {"state": "ready", "url": url}
            else:
                outcome = self.tools.permissions.ensure_delivery(account, url, data["requester"])
            if outcome["state"] == "ready":
                continue
            if outcome["state"] == "consent_required":
                data["pending_share"] = urls
                self.save(account, task, "needs_sharing", data)
                self.inbox.sender.send(
                    data["requester"],
                    "资料已找到，等分享授权。",
                    "share-wait-" + task + "-" + str(data.get("revision", 0)),
                )
                if hasattr(self.tools, "owner_id"):
                    self.inbox.sender.send(
                        self.tools.owner_id(),
                        "允许把这些资料用于原请求人的任务并交付吗？\n"
                        + "\n".join(urls)
                        + "\n同意请回复：允许分享 [任务:"
                        + task[:8]
                        + "]",
                        "share-approve-" + task + "-" + str(data.get("revision", 0)),
                    )
            elif outcome["state"] == "owner_required":
                self.wait_permission(account, task, data, url, "deliver", action, outcome)
            else:
                data["error"] = "分享权限检查失败：" + outcome.get("category", "需核对授权操作")
                data["manual_review"] = True
                self.report_blocked(
                    account, task, data, "资料已找到，但分享权限暂时无法核对，交付已暂停。"
                )
            return False
        data.pop("permission_wait", None)
        return True

    def wait_permission(self, account, task, data, url, purpose, action, outcome):
        # Contact an actual provider, not a guessed owner. Otherwise ask original requester.
        provider = data.get("wait", {}).get("peer") or data["requester"]
        chat = data.get("wait", {}).get("chat") or data["chat"]
        if not data.get("wait", {}).get("peer"):
            replies = [
                s
                for s in data["steps"]
                if s.get("tool") == "colleague_reply" and url in s.get("text", "") and s.get("peer")
            ]
            if replies and replies[-1]["peer"] != data["requester"]:
                with self.inbox.db() as db:
                    source = db.execute(
                        "SELECT chat FROM subscriptions WHERE account=? AND peer=?",
                        (account, replies[-1]["peer"]),
                    ).fetchone()
                if source:
                    provider, chat = replies[-1]["peer"], source[0]
        subject = self.tools.owner_id() if purpose == "read" else data["requester"]
        if hasattr(self.tools, "permission_recipient"):
            resolved = self.tools.permission_recipient.resolve(url, data)
            provider = resolved["peer"]
            chat = resolved.get("chat") or (data["chat"] if provider == data["requester"] else "")
            data["permission_notification_recipient"] = resolved
        data["permission_wait"] = {
            "url": url,
            "resource": self.tools.permissions.identity(url),
            "purpose": purpose,
            "subject": subject,
            "resume_action": action,
            "outcome": outcome,
        }
        since = data.get("wait", {}).get("since", time.time())
        data["wait"] = {"peer": provider, "chat": chat, "since": since, "kind": "permission"}
        data.pop("pending", None)
        if not self.save(account, task, "waiting_permission", data):
            return
        text = (
            "我目前无法读取这份文档，请给我只读权限，授权后回复“已授权”。"
            if purpose == "read"
            else "原请求人还没有这份文档的只读权限，请由有权管理的人授权，完成后回复“已授权”。"
        )
        if purpose == "edit":
            text = "这份文档目前只有查看权限，已申请编辑权限。请文档所有者批准，完成后回复“已授权”；目前没有修改正文。"
        if purpose == "read" and outcome.get("application_submitted") is False:
            text = "这份知识库链接无法读取，也未能提交平台权限申请。请给我只读权限，授权后回复“已授权”。"
        try:
            receipt = self.tools.permissions.notify(
                account,
                url,
                subject,
                purpose,
                provider,
                chat,
                text + "\n" + url + "\n[任务:" + task[:8] + "]",
            )
        except ReadError as exc:
            data["error"] = str(exc)
            data["manual_review"] = True
            self.report_blocked(account, task, data, "授权通知发送失败或结果未知，任务已暂停核对。")
            return
        if receipt:
            data["wait"].update(
                peer=receipt["provider"], chat=receipt["chat"], message_id=receipt["message_id"]
            )
            self.save(account, task, "waiting_permission", data)
