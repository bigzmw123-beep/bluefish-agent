"""Explicitly allowlisted groups; actor+chat scopes reuse the durable task pipeline."""

import json
import re
from pathlib import Path
from ...task_context import save_input
from .policy import PROFILE
from ...feishu_reader import ReadError, APIError
from ...teleagent_inbox import message_time


class GroupBridge:
    def __init__(self, inbox):
        self.inbox = inbox
        self.path = inbox.reader.root / "group-policy.json"
        with inbox.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS group_inputs(account TEXT,scope TEXT,resource TEXT,data TEXT,PRIMARY KEY(account,scope,resource))"
            )
        self.inbox.sender.group_policy_validator = lambda chat: any(
            g.get("enabled") and g.get("chat_id") == chat for g in self.policy()
        )

    def policy(self):
        if not self.path.exists():
            return []
        value = json.loads(self.path.read_text(encoding="utf-8"))
        account, _ = self.inbox.reader.cli.account()
        return value.get("groups", []) if value.get("account") == account else []

    def poll(self):
        account, _ = self.inbox.reader.cli.account()
        count = 0
        for group in self.policy():
            if not group.get("enabled"):
                continue
            status = self.inbox.reader.cli.call("auth", "status", "--json")
            status = status.get("data", status)
            own = status.get("identities", {}).get("user", {}).get("openId")
            chat = group["chat_id"]
            self.inbox.reader.add(chat, "已授权测试群")
            self.inbox.reader.sync(chat)
            with self.inbox.reader.db() as db:
                messages = [
                    json.loads(r[0])
                    for r in db.execute(
                        "SELECT payload FROM messages WHERE account=? AND chat_id=?",
                        (account, chat),
                    )
                ]
            verified = set()
            for message in messages:
                if message.get("deleted"):
                    continue
                actor = message.get("sender", {}).get("id")
                kind = message.get("msg_type")
                text = message.get("content", "")
                if not actor:
                    continue
                if actor in group.get("blocked_actor_ids", []):
                    continue
                if group.get("allowed_actor_ids") and actor not in group["allowed_actor_ids"]:
                    continue
                try:
                    body = json.loads(text)
                except (ValueError, TypeError):
                    body = {}
                text = body.get("text", text) if isinstance(body, dict) else text
                mentions = message.get("mentions", [])
                mentioned = bool(
                    own
                    and any(
                        (
                            m.get("id", {}).get("open_id")
                            if isinstance(m.get("id"), dict)
                            else m.get("id")
                        )
                        == own
                        for m in mentions
                    )
                )
                if kind == "text" and not (
                    text.startswith(("/任务 ", "/纠正 "))
                    or re.search(r"\[任务:[a-f0-9]{8,32}\]", text)
                    or mentioned
                ):
                    continue
                if kind == "text" and mentioned:
                    for mention in mentions:
                        if mention.get("key"):
                            text = text.replace(mention["key"], "")
                    message = {
                        **message,
                        "content": json.dumps({"text": text.strip()}, ensure_ascii=False),
                    }
                if kind not in ("text", "file"):
                    continue
                if actor not in verified:
                    if actor not in group.get("test_bot_ids", []):
                        result = self.inbox.reader.cli.call(
                            "contact",
                            "+search-user",
                            "--user-ids",
                            actor,
                            "--exclude-external-users",
                            "--as",
                            "user",
                            "--format",
                            "json",
                        ).get("data", {})
                        if not any(
                            u.get("open_id") == actor and u.get("is_cross_tenant") is False
                            for u in result.get("users", [])
                        ):
                            continue
                    verified.add(actor)
                destination = self.inbox.sender.group_destination(chat, actor)
                if kind == "file":
                    active = [
                        t
                        for t in self.inbox.message_router.candidates(account, chat, destination)
                        if t["state"] not in ("completed", "cancelled", "failed")
                    ]
                    if not active:
                        continue
                copied = {
                    **message,
                    "group_actor": actor,
                    "group_chat": chat,
                    "sender": {**message.get("sender", {}), "id": destination},
                }
                count += self.inbox.message_router.capture(
                    account, {"peer": destination, "chat": chat, "since": group["since"]}, [copied]
                )
        return count

    def announcement(self, destination):
        chat = self.inbox.sender.destination_chat(destination)
        if not chat or not any(
            g.get("enabled") and g.get("chat_id") == chat for g in self.policy()
        ):
            raise ReadError("群不在白名单")
        cli = self.inbox.reader.cli
        try:
            path = "/open-apis/docx/v1/chats/" + chat + "/announcement"
            metadata = cli._execute(("api", "GET", path, "--as", "user", "--format", "json")).get(
                "data", {}
            )
            if "content" in metadata:
                return metadata
            blocks = cli._execute(
                (
                    "api",
                    "GET",
                    path + "/blocks",
                    "--as",
                    "user",
                    "--params",
                    json.dumps({"page_size": 100}),
                    "--format",
                    "json",
                )
            ).get("data", {})
            return {
                "metadata": metadata,
                "blocks": blocks.get("items", []),
                "has_more": blocks.get("has_more", False),
                "scope": "最多一页100块，不把未读取部分视为空",
            }
        except APIError as exc:
            if exc.code != "404":
                raise
            return cli._execute(
                (
                    "api",
                    "GET",
                    "/open-apis/im/v1/chats/" + chat + "/announcement",
                    "--as",
                    "user",
                    "--format",
                    "json",
                )
            ).get("data", {})

    def files(self, destination):
        chat = self.inbox.sender.destination_chat(destination)
        if not chat or not any(
            g.get("enabled") and g.get("chat_id") == chat for g in self.policy()
        ):
            raise ReadError("群不在白名单")
        account, _ = self.inbox.reader.cli.account()
        with self.inbox.reader.db() as db:
            messages = [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT payload FROM messages WHERE account=? AND chat_id=?", (account, chat)
                )
            ]
        return {
            "files": [
                {
                    "message_id": m["message_id"],
                    "content": m.get("content", ""),
                    "created": message_time(m.get("create_time")),
                }
                for m in sorted(messages, key=lambda m: message_time(m.get("create_time")))
                if m.get("msg_type") == "file" and not m.get("deleted")
            ][-50:],
            "scope": "已同步消息中的最近50份附件；非群文件完整历史目录",
        }

    def prepare_file(self, message_id, data, core):
        account, _ = self.inbox.reader.cli.account()
        chat = self.inbox.sender.destination_chat(data["requester"])
        visible = self.files(data["requester"])["files"]
        candidates = [
            f
            for s in data["steps"]
            if s.get("tool") == "group_files"
            for f in s.get("result", {}).get("files", [])
        ]
        candidate = next((f for f in candidates if f["message_id"] == message_id), None)
        if not candidate or not chat or not any(f["message_id"] == message_id for f in visible):
            raise ReadError("附件没有当前群文件查询来源或已删除")
        metadata = json.loads(candidate["content"])
        key = metadata["file_key"]
        scope = PROFILE.scope(account, data["requester"])
        resource = data.get("task_id", "") + ":" + message_id + ":" + key
        with self.inbox.db() as db:
            cached = db.execute(
                "SELECT data FROM group_inputs WHERE account=? AND scope=? AND resource=?",
                (account, scope, resource),
            ).fetchone()
        if cached:
            result = json.loads(cached[0])
            data["prepared_input_ids"] = list(
                dict.fromkeys(data.get("prepared_input_ids", []) + [result["input_id"]])
            )
            if len(data["prepared_input_ids"]) > 5:
                raise ReadError("每任务最多五份文件")
            return result
        receipt = self.inbox.reader.download(chat, message_id, "file", key)
        if receipt["size"] > 10 * 1024 * 1024:
            raise ReadError("群附件超过10MB")
        raw = Path(receipt["path"]).read_bytes()
        from hashlib import sha256

        if sha256(raw).hexdigest() != receipt["sha256"]:
            raise ReadError("附件哈希校验失败")
        item = save_input(
            core.store,
            scope,
            metadata.get("file_name", "group-file.bin"),
            raw,
            task_id=data.get("task_id"),
        )
        identities = list(dict.fromkeys(data.get("prepared_input_ids", []) + [item["id"]]))
        if len(identities) > 5:
            raise ReadError("每任务最多五份文件")
        data["prepared_input_ids"] = identities
        result = {
            "input_id": item["id"],
            "name": item["name"],
            "source_chat": chat,
            "message_id": message_id,
            "sha256": receipt["sha256"],
        }
        with self.inbox.db() as db:
            db.execute(
                "INSERT INTO group_inputs VALUES(?,?,?,?)",
                (account, scope, resource, json.dumps(result, ensure_ascii=False)),
            )
        return result
