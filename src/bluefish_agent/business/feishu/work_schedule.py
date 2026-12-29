"""Feishu time hints and at-most-once reminders, independent of execution."""

import datetime as dt
import hashlib
import json
import re
import time


def schedule(text, now):
    info = {}
    if re.match(r"^(?:【加急】|\[加急\]|紧急[，,：:\s]|加急[，,：:\s]|优先处理)", text.strip()):
        info["priority"] = 1
    match = re.search(
        r"(截止(?:到)?|最晚)?\s*(今天|明天|后天|\d{4}-\d\d-\d\d)\s*(上午|下午|晚上)?(\d{1,2})(?:[:：](\d\d)|点(?:(\d\d?)分)?)\s*(前|之前|截止)?",
        text,
    )
    if not match or not (match[1] or match[7]):
        return info
    day, period, hour = match[2], match[3], int(match[4])
    if period in ("下午", "晚上") and hour < 12:
        hour += 12
    try:
        date = (
            dt.datetime.fromtimestamp(now).date()
            + dt.timedelta(days=["今天", "明天", "后天"].index(day))
            if "-" not in day
            else dt.date.fromisoformat(day)
        )
        info["due"] = dt.datetime.combine(
            date, dt.time(hour, int(match[5] or match[6] or 0))
        ).timestamp()
    except ValueError:
        pass
    return info


def reminders(state, data, now):
    due = data.get("due")
    if due and now >= due - 1800:
        label = "已到截止时间" if now >= due else "将在30分钟内截止"
        yield "due-" + str(due), data["requester"], label + "，任务尚未完成。"
    wait = data.get("wait", {})
    if (
        state == "waiting"
        and wait.get("message_id")
        and wait.get("since")
        and now - wait["since"] >= 86400
    ):
        yield (
            "waiting-" + wait["message_id"],
            data["requester"],
            "已等待同事回复超过24小时，仍未收到有效材料。",
        )
        if "【自动催办】" in data.get("original_goal", "") and wait.get("peer"):
            yield (
                "follow-" + wait["message_id"],
                wait["peer"],
                "之前询问的材料如有进展，麻烦回复一下，谢谢。",
            )


def tick(inbox, now=None):
    now = time.time() if now is None else now
    account, _ = inbox.reader.cli.account()
    with inbox.db() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS work_reminders(id TEXT PRIMARY KEY,state TEXT,created REAL)"
        )
        rows = db.execute(
            "SELECT task,state,data FROM agent_plans WHERE account=? AND state IN ('searching','acting','delegated','waiting','waiting_permission','resuming','needs_clarification') AND json_extract(data,'$.reminders_enabled')=1 AND (state='waiting' OR json_extract(data,'$.due') IS NOT NULL)",
            (account,),
        ).fetchall()
    for task, state, raw in rows:
        for kind, peer, body in reminders(state, json.loads(raw), now):
            key = (
                "rem-"
                + hashlib.sha256(json.dumps([account, task, kind, peer]).encode()).hexdigest()[:32]
            )
            with inbox.db() as db:
                if not db.execute(
                    "INSERT OR IGNORE INTO work_reminders SELECT ?,'pending',? FROM agent_plans WHERE account=? AND task=? AND state=? AND data=?",
                    (key, now, account, task, state, raw),
                ).rowcount:
                    continue
            try:
                inbox.sender.send(peer, f"[任务:{task[:8]}] " + body, key)
            except Exception:
                with inbox.db() as db:
                    db.execute("UPDATE work_reminders SET state='unknown' WHERE id=?", (key,))
                raise
            with inbox.db() as db:
                db.execute("UPDATE work_reminders SET state='sent' WHERE id=?", (key,))
