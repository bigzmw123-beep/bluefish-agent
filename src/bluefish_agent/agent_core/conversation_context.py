"""Scoped short conversation context; never a replacement for task requirements."""


class ConversationContext:
    def __init__(self, db):
        self.db = db
        with db() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS routing_context(account TEXT,chat TEXT,peer TEXT,message TEXT,role TEXT,text TEXT,created REAL,PRIMARY KEY(account,message));
                CREATE TABLE IF NOT EXISTS routing_summaries(account TEXT,chat TEXT,peer TEXT,summary TEXT,PRIMARY KEY(account,chat,peer));
            """)

    def append(self, account, chat, peer, message, role, text, created):
        with self.db() as c:
            c.execute(
                "INSERT OR IGNORE INTO routing_context VALUES(?,?,?,?,?,?,?)",
                (account, chat, peer, message, role, text, created),
            )
            old = c.execute(
                "SELECT role,text FROM routing_context WHERE account=? AND chat=? AND peer=? ORDER BY created DESC,rowid DESC LIMIT 6 OFFSET 10",
                (account, chat, peer),
            ).fetchall()
            if old:
                summary = "；".join(
                    r[0] + ":" + r[1].replace("\n", " ")[:70] for r in reversed(old)
                )[:600]
                c.execute(
                    "INSERT OR REPLACE INTO routing_summaries VALUES(?,?,?,?)",
                    (account, chat, peer, summary),
                )

    def snapshot(self, account, chat, peer):
        with self.db() as c:
            recent = c.execute(
                "SELECT role,text,message FROM routing_context WHERE account=? AND chat=? AND peer=? ORDER BY created DESC,rowid DESC LIMIT 10",
                (account, chat, peer),
            ).fetchall()
            summary = c.execute(
                "SELECT summary FROM routing_summaries WHERE account=? AND chat=? AND peer=?",
                (account, chat, peer),
            ).fetchone()
        return {
            "recent": [
                {"role": r[0], "text": r[1][:1200], "message_id": r[2]} for r in reversed(recent)
            ],
            "summary": summary[0] if summary else "",
            "note": "摘要仅用于理解指代；任务目标和逐条补充要求另行持久保存。",
        }
