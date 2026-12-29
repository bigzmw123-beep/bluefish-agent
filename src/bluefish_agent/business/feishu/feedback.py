"""Local correction labels. Original messages stay in the scoped inbox."""

LABELS = {
    "忽略": "chat",
    "工作问答": "work_question",
    "新任务": "new_task",
    "续办": "followup",
    "补料": "reply",
    "查进度": "status",
    "取消": "cancel",
    "澄清": "clarify",
}


def record(inbox, account, chat, peer, message):
    label = LABELS.get(message["content"].strip()[3:].strip())
    if not label:
        return "可纠正为" + "、".join(LABELS) + "。"
    parent = (
        message.get("parent_id")
        or message.get("reply_to_message_id")
        or (
            message["reply_to"].get("message_id")
            if isinstance(message.get("reply_to"), dict)
            else None
        )
    )
    with inbox.db() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS intent_feedback(account TEXT,chat TEXT,peer TEXT,message TEXT,predicted TEXT,corrected TEXT,PRIMARY KEY(account,chat,peer,message))"
        )
        row = db.execute(
            "SELECT message,decision FROM routed_messages WHERE account=? AND chat=? AND peer=? AND state='done' AND decision!='feedback' AND (? IS NULL OR message=?) ORDER BY rowid DESC LIMIT 1",
            (account, chat, peer, parent, parent),
        ).fetchone()
        if not row:
            return "没有找到可纠正的本人消息。"
        db.execute(
            "INSERT OR REPLACE INTO intent_feedback VALUES(?,?,?,?,?,?)",
            (account, chat, peer, row[0], row[1], label),
        )
    return "已记录纠正，原任务状态不变。"


def examples(inbox, account, chat, peer):
    """Feedback is contextual evidence only. Never turn corrections into executable rules."""
    with inbox.db() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='intent_feedback'").fetchone():
            return []
        rows = db.execute(
            """
            SELECT substr(json_extract(r.payload,'$.content'),1,120),f.corrected
            FROM intent_feedback f JOIN routed_messages r
            ON (f.account,f.chat,f.peer,f.message)=(r.account,r.chat,r.peer,r.message)
            WHERE f.account=? AND f.chat=? AND f.peer=? AND f.corrected IN ('chat','work_question','new_task','followup','status','clarify')
            ORDER BY f.rowid DESC LIMIT 3
        """,
            (account, chat, peer),
        )
        return [{"message": text, "label": label} for text, label in rows]
