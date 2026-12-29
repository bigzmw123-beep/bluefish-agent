"""Read-only Feishu ingestion. No agent, model, or message sending dependency."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import time
from contextlib import contextmanager
from datetime import datetime, timezone


class ReadError(RuntimeError):
    pass


class IdentityUnavailable(ReadError):
    """Identity must be reverified; no platform operation may proceed."""

    retryable = True


class APIError(ReadError):
    """Sanitized machine-readable failure; do not infer ACL errors from any failure."""

    def __init__(self, message, code="", subtype="", scopes=()):
        super().__init__(message)
        self.code, self.subtype, self.scopes = str(code), subtype, tuple(scopes)


class TransientReadError(ReadError):
    pass


class RateLimited(ReadError):
    def __init__(self, retry_after=5):
        self.retry_after = max(1, min(300, float(retry_after)))
        super().__init__(f"飞书接口限流，至少等待{self.retry_after:g}秒")


def private_root() -> Path:
    explicit = os.environ.get("BLUEFISH_FEISHU_HOME")
    if explicit:
        return Path(explicit)
    # Desktop Explorer and a packaged development host may virtualize AppData
    # differently. Installation-wide configuration pins both to the same home.
    config = (
        Path(os.environ.get("BLUEFISH_ROOT", "D:/QQ-AI")) / "app/integrations/feishu-runtime.json"
    )
    if config.exists():
        try:
            value = json.loads(config.read_text(encoding="utf-8"))["data_home"]
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError("data_home must be absolute")
            return Path(value)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ReadError("飞书运行目录配置无效，请检查 feishu-runtime.json") from exc
    return Path(os.environ.get("LOCALAPPDATA") or str(Path.home())) / "BlueFish" / "feishu-reader"


class LarkCLI:
    """Only explicitly allowlisted read commands; never invoke a shell."""

    ALLOWED = {
        ("auth", "status"),
        ("contact", "+search-user"),
        ("contact", "+search-bot"),
        ("im", "+chat-search"),
        ("im", "+chat-list"),
        ("im", "+chat-messages-list"),
        ("im", "+messages-resources-download"),
        ("docs", "+fetch"),
        ("docs", "+search"),
        ("im", "+messages-search"),
    }

    def __init__(self, executable: Path, root: Path):
        self.executable = str(executable.resolve())
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def call(self, *args: str) -> dict:
        if tuple(args[:2]) not in self.ALLOWED:
            raise ReadError("此模块只允许查询和下载")
        if any(x in args for x in ("--as=bot", "--yes", "--data", "--profile")):
            raise ReadError("不允许更换身份或执行写操作")
        if args[0] != "auth" and ("--as" not in args or args[args.index("--as") + 1] != "user"):
            raise ReadError("必须使用本人授权身份")
        try:
            return self._execute(args)
        except TransientReadError:
            # Only the base read allowlist retries. SendingCLI's write extensions
            # deliberately do not inherit retries for unknown side effects.
            if tuple(args[:2]) not in LarkCLI.ALLOWED:
                raise
            return self._execute(args)

    def search_applications(self, query, page_token=""):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 50:
            raise ReadError("应用搜索词应为1至50字")
        params = {"page_size": 20, "user_id_type": "open_id"}
        if page_token:
            params["page_token"] = page_token
        return self._execute(
            (
                "api",
                "POST",
                "/open-apis/search/v2/app",
                "--as",
                "user",
                "--params",
                json.dumps(params),
                "--data",
                json.dumps({"query": query}, ensure_ascii=False),
                "--format",
                "json",
            )
        )

    def read_user_profiles(self, user_ids):
        if (
            not isinstance(user_ids, list)
            or not 1 <= len(user_ids) <= 100
            or any(
                not isinstance(uid, str) or not re.fullmatch(r"ou_[A-Za-z0-9_-]+", uid)
                for uid in user_ids
            )
        ):
            raise ReadError("名片读取需要1至100个实际联系人标识")
        body = {
            "user_ids": user_ids,
            "query_option": {"include_description": True, "include_personal_status": False},
        }
        return self._execute(
            (
                "contact",
                "user_profiles",
                "batch_query",
                "--as",
                "user",
                "--user-id-type",
                "open_id",
                "--data",
                json.dumps(body),
                "--format",
                "json",
            )
        )

    def read_chat_page(self, chat_id, start, end, token=""):
        if not re.fullmatch(r"oc_[A-Za-z0-9_-]+", chat_id):
            raise ReadError("会话标识无效")
        params = {
            "container_id_type": "chat",
            "container_id": chat_id,
            "start_time": str(int(start)),
            "end_time": str(int(end)),
            "sort_type": "ByCreateTimeAsc",
            "page_size": 50,
            "user_id_type": "open_id",
        }
        if token:
            params["page_token"] = token
        response = self._execute(
            (
                "api",
                "GET",
                "/open-apis/im/v1/messages",
                "--as",
                "user",
                "--params",
                json.dumps(params),
                "--format",
                "json",
            )
        )
        data = response.get("data", {})
        if not isinstance(data.get("items"), list):
            raise ReadError("原生消息列表格式异常")
        return {
            "messages": [
                {**m, "content": m.get("body", {}).get("content", "")} for m in data["items"]
            ],
            "has_more": data.get("has_more"),
            "page_token": data.get("page_token"),
        }

    def _execute(self, args):
        env = dict(
            os.environ, LARKSUITE_CLI_NO_UPDATE_NOTIFIER="1", LARKSUITE_CLI_NO_SKILLS_NOTIFIER="1"
        )
        try:
            proc = subprocess.run(
                [self.executable, *args],
                cwd=self.root,
                env=env,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ReadError("飞书工具未启动或请求超时；未推进同步进度") from exc
        try:
            result = json.loads(proc.stdout if proc.returncode == 0 else proc.stderr)
        except (ValueError, TypeError) as exc:
            raise TransientReadError("飞书工具返回格式异常；未推进同步进度") from exc
        # Management `auth status` uses an unwrapped diagnostic object, unlike API calls.
        status_ok = (
            args[:2] == ("auth", "status")
            and "identities" in result
            and result.get("identity") in ("user", "bot", "none")
        )
        if proc.returncode or (result.get("ok") is not True and not status_ok):
            error = result.get("error", {})
            if error.get("code") in (429, 99991400, 99991401) or error.get("subtype") in (
                "rate_limited",
                "rate_limit",
            ):
                delay = error.get("retry_after", 5)
                try:
                    delay = float(delay)
                except (TypeError, ValueError):
                    delay = 5
                raise RateLimited(delay)
            # Do not expose raw API diagnostics, tokens, file URLs, or chat contents.
            code = str(error.get("code", ""))[:24]
            subtype = re.sub(r"[^a-zA-Z0-9_-]", "", str(error.get("subtype", "")))[:64]
            scopes = [
                x
                for x in error.get("missing_scopes", [])
                if isinstance(x, str) and re.fullmatch(r"[\w:.-]+", x)
            ]
            raise APIError(
                f"飞书请求失败：{subtype or '权限或连接异常'} {code}"
                + ("；缺少权限：" + ", ".join(scopes) if scopes else ""),
                code,
                subtype,
                scopes,
            )
        if args[0] != "auth" and result.get("identity") != "user":
            raise ReadError("返回身份不是本人，已停止读取")
        return result

    def account(self) -> tuple[str, str]:
        response = self.call("auth", "status", "--json", "--verify")
        data = response.get("data", response)
        user = data.get("identities", {}).get("user", {})
        uid = user.get("openId")
        if (
            data.get("identity") != "user"
            or data.get("verified") is not True
            or not isinstance(uid, str)
            or not uid
        ):
            raise IdentityUnavailable("尚未验证本人登录，请先完成飞书授权")
        if not data.get("appId"):
            raise ReadError("未能确认应用身份，已停止读取")
        scope = hashlib.sha256((str(data["appId"]) + ":" + uid).encode()).hexdigest()
        return scope, user.get("userName") or "已授权用户"


def resource_keys(message: dict) -> list[tuple[str, str]]:
    """Extract only resource identifiers actually present in this message."""
    if message.get("deleted"):
        return []
    content = message.get("content", "")
    text = content if isinstance(content, str) else json.dumps(content)
    found = []
    for key in re.findall(r"\b(?:img|file)_[A-Za-z0-9_-]+", text):
        item = ("image" if key.startswith("img_") else "file", key)
        if item not in found:
            found.append(item)
    return found


class FeishuReader:
    def __init__(self, cli: LarkCLI, root: Path):
        self.cli, self.root = cli, root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "messages.sqlite3"
        with self.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS targets(
                    account TEXT, chat_id TEXT, name TEXT, checkpoint REAL DEFAULT 0,
                    PRIMARY KEY(account,chat_id));
                CREATE TABLE IF NOT EXISTS messages(
                    account TEXT, chat_id TEXT, message_id TEXT, payload TEXT,
                    PRIMARY KEY(account,chat_id,message_id));
                CREATE TABLE IF NOT EXISTS attachments(
                    account TEXT, chat_id TEXT, message_id TEXT, resource_key TEXT,
                    path TEXT, sha256 TEXT, size INTEGER,
                    PRIMARY KEY(account,chat_id,message_id,resource_key));
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def search(self, keyword: str, people: bool = False) -> list[dict]:
        if not keyword.strip():
            raise ReadError("请填写同事姓名或群名")
        self.cli.account()
        args = (
            ["contact", "+search-user", "--has-chatted"]
            if people
            else ["im", "+chat-search", "--search-types", "private,public_joined,external"]
        )
        response = self.cli.call(
            *args, "--query", keyword.strip(), "--as", "user", "--format", "json"
        )
        data = response.get("data", {})
        rows = data.get("users", []) if people else data.get("chats", [])
        return [
            {
                "chat_id": row.get("p2p_chat_id") if people else row.get("chat_id"),
                "name": (row.get("localized_name") if people else row.get("name")) or "未命名会话",
            }
            for row in rows
            if (row.get("p2p_chat_id") if people else row.get("chat_id"))
        ]

    def joined_chats(self) -> list[dict]:
        """Enumerate joined conversations for explicit selection, not keyword search."""
        account, _ = self.cli.account()
        rows, seen, token = {}, set(), ""
        for _ in range(100):
            args = [
                "im",
                "+chat-list",
                "--as",
                "user",
                "--types",
                "p2p,group",
                "--page-size",
                "100",
                "--format",
                "json",
            ]
            if token:
                args += ["--page-token", token]
            data = self.cli.call(*args).get("data", {})
            if not isinstance(data.get("chats"), list) or not isinstance(
                data.get("has_more"), bool
            ):
                raise ReadError("会话列表格式异常")
            for row in data["chats"]:
                cid = row.get("chat_id")
                if not isinstance(cid, str) or not re.fullmatch(r"oc_[A-Za-z0-9_-]+", cid):
                    raise ReadError("会话标识异常")
                rows[cid] = {"chat_id": cid, "name": row.get("name") or "未命名会话"}
                if row.get("p2p_target_type") == "user" and row.get("p2p_target_id"):
                    rows[cid]["peer_id"] = row["p2p_target_id"]
            if not data["has_more"]:
                break
            token = data.get("page_token")
            if not isinstance(token, str) or not token or token in seen:
                raise ReadError("会话列表分页异常")
            seen.add(token)
        else:
            raise ReadError("会话列表超过本次读取上限")
        if self.cli.account()[0] != account:
            raise ReadError("登录账号已变更，请重新获取会话列表")
        return list(rows.values())

    def add(self, chat_id: str, name: str) -> None:
        if not re.fullmatch(r"oc_[A-Za-z0-9_-]+", chat_id):
            raise ReadError("会话标识无效")
        account, _ = self.cli.account()
        with self.db() as db:
            db.execute(
                "INSERT INTO targets(account,chat_id,name) VALUES(?,?,?) "
                "ON CONFLICT(account,chat_id) DO UPDATE SET name=excluded.name",
                (account, chat_id, name),
            )

    def targets(self) -> list[dict]:
        account, _ = self.cli.account()
        with self.db() as db:
            return [
                dict(r) for r in db.execute("SELECT * FROM targets WHERE account=?", (account,))
            ]

    def sync(self, chat_id: str, initial_hours: int = 24, now: float | None = None) -> dict:
        account, _ = self.cli.account()
        end = time.time() if now is None else now
        with self.db() as db:
            target = db.execute(
                "SELECT * FROM targets WHERE account=? AND chat_id=?", (account, chat_id)
            ).fetchone()
        if target is None:
            raise ReadError("请先把此会话加入读取列表")
        start = (
            max(0, target["checkpoint"] - 120)
            if target["checkpoint"]
            else max(0, end - initial_hours * 3600)
        )
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
        token, seen, messages = "", set(), {}
        for _ in range(100):
            args = [
                "im",
                "+chat-messages-list",
                "--as",
                "user",
                "--chat-id",
                chat_id,
                "--start",
                iso(start),
                "--end",
                iso(end),
                "--order",
                "asc",
                "--page-size",
                "50",
                "--no-reactions",
                "--format",
                "json",
            ]
            if token:
                args += ["--page-token", token]
            data = (
                self.cli.read_chat_page(chat_id, start, end, token)
                if getattr(self.cli, "preserve_reply_metadata", False)
                else self.cli.call(*args).get("data", {})
            )
            if not isinstance(data.get("messages"), list) or not isinstance(
                data.get("has_more"), bool
            ):
                raise ReadError("消息分页格式异常；未推进同步进度")
            for message in data["messages"]:
                mid = message.get("message_id")
                if not isinstance(mid, str) or not mid:
                    raise ReadError("消息缺少标识；未推进同步进度")
                if message.get("deleted"):
                    message = {
                        "message_id": mid,
                        "deleted": True,
                        "msg_type": message.get("msg_type"),
                        "content": "",
                    }
                messages[mid] = message
            if not data["has_more"]:
                break
            token = data.get("page_token")
            if not isinstance(token, str) or not token or token in seen:
                raise ReadError("分页游标异常；未推进同步进度")
            seen.add(token)
        else:
            raise ReadError("超过本次分页上限；未推进同步进度，请缩小首次读取时长")
        if self.cli.account()[0] != account:
            raise ReadError("登录账号已变更，已取消本次写入")
        new = 0
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            # Refuse a stale concurrently completed run overwriting a newer checkpoint.
            current = db.execute(
                "SELECT checkpoint FROM targets WHERE account=? AND chat_id=?", (account, chat_id)
            ).fetchone()
            if current[0] != target["checkpoint"]:
                raise ReadError("此会话已有另一轮同步完成，请重试")
            for mid, message in messages.items():
                exists = db.execute(
                    "SELECT 1 FROM messages WHERE account=? AND chat_id=? AND message_id=?",
                    (account, chat_id, mid),
                ).fetchone()
                new += not bool(exists)
                db.execute(
                    "INSERT INTO messages VALUES(?,?,?,?) ON CONFLICT(account,chat_id,message_id) "
                    "DO UPDATE SET payload=excluded.payload",
                    (account, chat_id, mid, json.dumps(message, ensure_ascii=False)),
                )
            db.execute(
                "UPDATE targets SET checkpoint=? WHERE account=? AND chat_id=?",
                (end, account, chat_id),
            )
        return {"fetched": len(messages), "new": new, "checkpoint": end}

    def messages(self, chat_id: str) -> list[dict]:
        account, _ = self.cli.account()
        with self.db() as db:
            return [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT payload FROM messages WHERE account=? AND chat_id=? ORDER BY rowid DESC LIMIT 200",
                    (account, chat_id),
                )
            ]

    def download(self, chat_id: str, message_id: str, kind: str, key: str) -> dict:
        account, _ = self.cli.account()
        with self.db() as db:
            row = db.execute(
                "SELECT payload FROM messages WHERE account=? AND chat_id=? AND message_id=?",
                (account, chat_id, message_id),
            ).fetchone()
        if row is None or (kind, key) not in resource_keys(json.loads(row[0])):
            raise ReadError("附件与本地已读取消息不匹配")
        name = hashlib.sha256((chat_id + message_id + key).encode()).hexdigest() + ".bin"
        relative = Path("attachments") / account / name
        from .path_utils import native_path

        destination = native_path(self.cli.root / relative)
        destination.parent.mkdir(parents=True, exist_ok=True)
        self.cli.call(
            "im",
            "+messages-resources-download",
            "--as",
            "user",
            "--message-id",
            message_id,
            "--file-key",
            key,
            "--type",
            kind,
            "--output",
            relative.as_posix(),
            "--format",
            "json",
        )
        if self.cli.account()[0] != account:
            destination.unlink(missing_ok=True)
            raise ReadError("登录账号已变更，已丢弃下载文件")
        if (
            not destination.is_file()
            or destination.resolve().parent != destination.parent.resolve()
        ):
            raise ReadError("附件没有保存到预期位置")
        digest = hashlib.sha256()
        with destination.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        result = {
            "path": str(destination),
            "sha256": digest.hexdigest(),
            "size": destination.stat().st_size,
        }
        with self.db() as db:
            db.execute(
                "INSERT OR REPLACE INTO attachments VALUES(?,?,?,?,?,?,?)",
                (
                    account,
                    chat_id,
                    message_id,
                    key,
                    result["path"],
                    result["sha256"],
                    result["size"],
                ),
            )
        return result
