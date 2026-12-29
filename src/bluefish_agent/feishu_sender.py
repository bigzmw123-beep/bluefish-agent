"""Explicit outbound messages; separate from read-only ingestion."""

from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3

from .feishu_reader import LarkCLI, ReadError, private_root
from .path_utils import native_path


class SendingCLI(LarkCLI):
    ALLOWED = LarkCLI.ALLOWED | {("im", "+messages-send")}


class FeishuSender:
    def __init__(self, cli):
        self.cli = cli
        self.path = cli.root / "outbound.sqlite3"
        with self.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests(account TEXT,request_id TEXT,digest TEXT,state TEXT,result TEXT,PRIMARY KEY(account,request_id))"
            )
            db.execute(
                "CREATE TABLE IF NOT EXISTS group_destinations(account TEXT,destination TEXT,chat TEXT,actor TEXT,PRIMARY KEY(account,destination))"
            )

    def group_destination(self, chat, actor):
        if not re.fullmatch(r"oc_[A-Za-z0-9_-]+", chat):
            raise ReadError("群标识无效")
        account, _ = self.cli.account()
        destination = "group:" + hashlib.sha256((account + chat + actor).encode()).hexdigest()[:32]
        with self.db() as db:
            db.execute(
                "INSERT OR IGNORE INTO group_destinations VALUES(?,?,?,?)",
                (account, destination, chat, actor),
            )
        return destination

    def destination_chat(self, destination):
        account, _ = self.cli.account()
        with self.db() as db:
            row = db.execute(
                "SELECT chat FROM group_destinations WHERE account=? AND destination=?",
                (account, destination),
            ).fetchone()
        return row[0] if row else None

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, timeout=10)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def is_outbound(self, account, peer, text, message_id):
        digest = hashlib.sha256(json.dumps([peer, text], ensure_ascii=False).encode()).hexdigest()
        with self.db() as db:
            for row in db.execute(
                "SELECT state,result,digest FROM requests WHERE account=?", (account,)
            ):
                if json.loads(row[1] or "{}").get("message_id") == message_id:
                    return True
                if row[0] in ("pending", "uncertain") and row[2] == digest:
                    return True
        return False

    def task_for_receipt(self, account, message_id):
        with self.db() as db:
            for row in db.execute(
                "SELECT request_id,result FROM requests WHERE account=?", (account,)
            ):
                if json.loads(row[1] or "{}").get("message_id") == message_id:
                    match = re.match(
                        r"(?:ack|ask|wait|clarify|ta|share-wait|share-approve)-([a-f0-9]{32})",
                        row[0],
                    )
                    if match:
                        return match[1]
        return None

    def contacts(self, query):
        if not isinstance(query, str) or not query.strip() or len(query) > 50:
            raise ReadError("请填写50字以内的联系人姓名")
        self.cli.account()
        response = self.cli.call(
            "contact",
            "+search-user",
            "--query",
            query,
            "--exclude-external-users",
            "--as",
            "user",
            "--format",
            "json",
        )
        return [
            {"name": u.get("localized_name"), "user_id": u["open_id"]}
            for u in response.get("data", {}).get("users", [])
            if u.get("is_cross_tenant") is False
        ]

    def send(self, user_id, text, request_id):
        return self._send(user_id, text, request_id, ("--text", text))

    def send_file(self, user_id, path, request_id, sha256):
        source = native_path(path)
        if not source.is_file() or source.stat().st_size > 10 * 1024 * 1024:
            raise ReadError("交付文件不存在或超过10MB")
        raw = source.read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha256:
            raise ReadError("交付文件与验收记录不一致")
        account, _ = self.cli.account()
        relative = Path("outbound-files") / account / sha256 / source.name
        target = native_path(self.cli.root / relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        content = json.dumps({"file_sha256": sha256, "name": source.name}, ensure_ascii=False)
        return self._send(user_id, content, request_id, ("--file", relative.as_posix()))

    def _send(self, user_id, text, request_id, content_args):
        chat = (
            self.destination_chat(user_id)
            if isinstance(user_id, str) and user_id.startswith("group:")
            else None
        )
        if (
            chat
            and callable(getattr(self, "group_policy_validator", None))
            and not self.group_policy_validator(chat)
        ):
            raise ReadError("群已禁用，停止发送")
        if not isinstance(user_id, str) or not (
            chat or re.fullmatch(r"ou_[A-Za-z0-9_-]+", user_id)
        ):
            raise ReadError("联系人标识无效，请先查询联系人")
        if not isinstance(text, str) or not text.strip() or len(text.encode()) > 10000:
            raise ReadError("消息不能为空，且不能超过10000字节")
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{8,50}", request_id):
            raise ReadError("请求编号应为8至50位字母、数字、短横线或下划线")
        account, _ = self.cli.account()
        digest = hashlib.sha256(
            json.dumps([user_id, text], ensure_ascii=False).encode()
        ).hexdigest()
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT digest,state,result FROM requests WHERE account=? AND request_id=?",
                (account, request_id),
            ).fetchone()
            if row:
                if row[0] != digest:
                    raise ReadError("同一请求编号不能用于不同消息")
                if row[1] == "sent":
                    return json.loads(row[2])
                raise ReadError("此请求已尝试，结果失败或待核对；请先检查飞书会话，避免重复发送")
            db.execute(
                "INSERT INTO requests VALUES(?,?,?,?,?)",
                (account, request_id, digest, "pending", "{}"),
            )
        try:
            response = self.cli.call(
                "im",
                "+messages-send",
                "--as",
                "user",
                *(("--chat-id", chat) if chat else ("--user-id", user_id)),
                *content_args,
                "--idempotency-key",
                request_id,
                "--format",
                "json",
            )
            result = response.get("data", {})
            if not result.get("message_id"):
                raise ReadError("发送结果缺少消息编号，请核对飞书会话")
        except Exception:
            with self.db() as db:
                db.execute(
                    "UPDATE requests SET state='uncertain' WHERE account=? AND request_id=?",
                    (account, request_id),
                )
            raise
        with self.db() as db:
            db.execute(
                "UPDATE requests SET state='sent',result=? WHERE account=? AND request_id=?",
                (json.dumps(result), account, request_id),
            )
        return result


def make_server(sender, token, port=8786):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def respond(self, status, value):
            data = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            if self.headers.get("Origin") or not secrets.compare_digest(
                self.headers.get("Authorization", ""), "Bearer " + token
            ):
                return self.respond(401, {"ok": False, "error": "本机接口令牌无效"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 20000:
                    raise ReadError("请求大小无效")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ReadError("请求应为JSON对象")
                if self.path == "/contacts":
                    result = sender.contacts(body.get("query"))
                elif self.path == "/messages":
                    result = sender.send(
                        body.get("user_id"), body.get("text"), body.get("request_id")
                    )
                else:
                    return self.respond(404, {"ok": False})
                self.respond(200, {"ok": True, "data": result})
            except (ReadError, ValueError) as exc:
                self.respond(400, {"ok": False, "error": str(exc)})
            except Exception:
                self.respond(
                    500, {"ok": False, "error": "请求未完成；请核对飞书会话，不要自动重发"}
                )

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    root = private_root()
    executable = Path(
        os.environ.get(
            "BLUEFISH_LARK_CLI",
            "D:/QQ-AI/tools/feishu-cli/node_modules/@larksuite/cli/bin/lark-cli.exe",
        )
    )
    cli = SendingCLI(executable, root)
    config_path = root / "sending-api.json"
    config = (
        json.loads(config_path.read_text())
        if config_path.exists()
        else {"url": "http://127.0.0.1:8786", "token": secrets.token_urlsafe(32)}
    )
    server = make_server(FeishuSender(cli), config["token"])
    config_path.write_text(json.dumps(config, indent=2), encoding="utf-8")
    server.serve_forever()


if __name__ == "__main__":
    main()
