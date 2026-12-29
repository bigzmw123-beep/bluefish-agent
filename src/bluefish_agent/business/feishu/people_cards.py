"""Read visible colleague cards; never imply organization-wide bio search."""

from contextlib import contextmanager
import hashlib
import sqlite3
import time
from ...feishu_reader import ReadError


class PeopleCards:
    def __init__(self, reader):
        self.reader, self.cli = reader, reader.cli
        self.path = reader.root / "people-cards.sqlite3"
        with self.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS cards(account TEXT,user_id TEXT,ref TEXT,name TEXT,department TEXT,signature TEXT,updated REAL,PRIMARY KEY(account,user_id))"
            )

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def refresh(self, account, users):
        users = [u for u in users if u.get("is_cross_tenant") is False and u.get("open_id")]
        if not users:
            return
        response = self.cli.read_user_profiles([u["open_id"] for u in users]).get("data", {})
        if not isinstance(response.get("user_profiles"), list):
            raise ReadError("名片接口返回格式异常")
        profiles = {p.get("user_id"): p for p in response["user_profiles"]}
        if self.cli.account()[0] != account:
            raise ReadError("账号已变化，名片不写入索引")
        with self.db() as db:
            for user in users:
                profile = profiles.get(user["open_id"], {})
                description = profile.get("description")
                signature = (
                    description.get("default_value") if isinstance(description, dict) else None
                )
                if not isinstance(signature, str):
                    signature = user.get("signature", "")
                if not isinstance(signature, str):
                    signature = ""
                ref = hashlib.sha256((account + ":" + user["open_id"]).encode()).hexdigest()[:24]
                db.execute(
                    "INSERT OR REPLACE INTO cards VALUES(?,?,?,?,?,?,?)",
                    (
                        account,
                        user["open_id"],
                        ref,
                        user.get("localized_name", ""),
                        user.get("department", ""),
                        signature,
                        time.time(),
                    ),
                )

    def search(self, query):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 50:
            raise ReadError("请填写1至50字的姓名或业务关键词")
        account, _ = self.cli.account()
        data = self.cli.call(
            "contact",
            "+search-user",
            "--query",
            query,
            "--exclude-external-users",
            "--as",
            "user",
            "--format",
            "json",
        ).get("data", {})
        self.refresh(account, data.get("users", []))
        # Bounded enrichment of existing personal conversations, not a tenant dump.
        ids = list(
            dict.fromkeys(c["peer_id"] for c in self.reader.joined_chats() if c.get("peer_id"))
        )
        indexed_ids = ids[:100]
        with self.db() as db:
            fresh = {
                r[0]
                for r in db.execute(
                    "SELECT user_id FROM cards WHERE account=? AND updated>?",
                    (account, time.time() - 300),
                )
            }
        missing = [uid for uid in indexed_ids if uid not in fresh]
        for offset in range(0, len(missing), 50):
            rows = (
                self.cli.call(
                    "contact",
                    "+search-user",
                    "--user-ids",
                    ",".join(missing[offset : offset + 50]),
                    "--as",
                    "user",
                    "--format",
                    "json",
                )
                .get("data", {})
                .get("users", [])
            )
            self.refresh(account, rows)
        if self.cli.account()[0] != account:
            raise ReadError("账号已变化，停止名片搜索")
        # Revalidate matches as current same-organization users before returning.
        with self.db() as db:
            rows = [
                dict(r)
                for r in db.execute("SELECT * FROM cards WHERE account=?", (account,))
                if query.casefold()
                in " ".join(str(r[k]) for k in ("name", "department", "signature")).casefold()
            ]
        current = set()
        for offset in range(0, len(rows), 50):
            users = (
                self.cli.call(
                    "contact",
                    "+search-user",
                    "--user-ids",
                    ",".join(r["user_id"] for r in rows[offset : offset + 50]),
                    "--as",
                    "user",
                    "--format",
                    "json",
                )
                .get("data", {})
                .get("users", [])
            )
            current.update(
                u["open_id"]
                for u in users
                if u.get("is_cross_tenant") is False and u.get("open_id")
            )
        matches = [
            {
                "ref": r["ref"],
                "name": r["name"],
                "department": r["department"],
                "signature": r["signature"],
                "matched_fields": [
                    k
                    for k in ("name", "department", "signature")
                    if query.casefold() in r[k].casefold()
                ],
            }
            for r in rows
            if r["user_id"] in current
        ]
        return {
            "cards": matches[:20],
            "has_more_matches": len(matches) > 20,
            "remote_name_search_incomplete": bool(data.get("has_more")),
            "coverage": "按姓名等信息搜索联系人，加搜索已索引的个人会话名片；不是全组织签名全文搜索",
            "known_conversations": len(ids),
            "index_refresh_limit": 100,
            "more_known_contacts": len(ids) > 100,
        }

    def read(self, ref):
        account, _ = self.cli.account()
        with self.db() as db:
            row = db.execute(
                "SELECT * FROM cards WHERE account=? AND ref=?", (account, ref)
            ).fetchone()
        if row is None:
            raise ReadError("名片编号没有本账号的搜索来源")
        data = self.cli.call(
            "contact",
            "+search-user",
            "--user-ids",
            row["user_id"],
            "--as",
            "user",
            "--format",
            "json",
        ).get("data", {})
        users = [
            u
            for u in data.get("users", [])
            if u.get("open_id") == row["user_id"] and u.get("is_cross_tenant") is False
        ]
        if len(users) != 1:
            raise ReadError("联系人不在组织内或名片不可见")
        self.refresh(account, users)
        with self.db() as db:
            card = dict(
                db.execute(
                    "SELECT * FROM cards WHERE account=? AND ref=?", (account, ref)
                ).fetchone()
            )
        return {
            "ref": ref,
            "person": {
                "name": card["name"],
                "user_id": card["user_id"],
                "chat_id": users[0].get("p2p_chat_id", ""),
            },
            "department": card["department"],
            "signature": card["signature"],
            "source": "visible_person_card",
            "note": "名片匹配只是联系人线索，空签名不补写；不能推断其必然负责该产品",
        }
