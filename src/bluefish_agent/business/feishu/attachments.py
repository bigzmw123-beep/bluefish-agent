"""Associate received files before downloading; preserve immutable task-local inputs."""

import hashlib
import json
from pathlib import Path
import secrets
from ...task_context import save_input
from ...feishu_reader import ReadError
from .policy import PROFILE
from .task_store import TaskRepository


class TaskAttachments:
    def __init__(self, inbox, core, repository=None):
        self.inbox, self.core = inbox, core
        self.repository = (
            repository
            or getattr(getattr(inbox, "coordinator", None), "repository", None)
            or TaskRepository(inbox.db)
        )
        with inbox.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS task_material_inputs(account TEXT,task TEXT,message TEXT,input TEXT,provider TEXT,data TEXT,PRIMARY KEY(account,task,message))"
            )

    def attach(self, account, task, message, peer, chat):
        mid = message["message_id"]
        file = message["file"]
        with self.inbox.db() as db:
            old = db.execute(
                "SELECT 1 FROM task_material_inputs WHERE account=? AND task=? AND message=?",
                (account, task, mid),
            ).fetchone()
            request = db.execute(
                "SELECT peer FROM tasks WHERE account=? AND task_id=?", (account, task)
            ).fetchone()
        if old:
            return
        if not request:
            raise ReadError("附件目标任务不存在")
        receipt = self.inbox.reader.download(chat, mid, "file", file["file_key"])
        path = Path(receipt["path"])
        if receipt["size"] > 10 * 1024 * 1024 or path.stat().st_size > 10 * 1024 * 1024:
            raise ReadError("单份补料附件最多10MB")
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != receipt["sha256"]:
            raise ReadError("附件下载校验失败")
        item = save_input(
            self.core.store,
            PROFILE.scope(account, request["peer"]),
            file["file_name"],
            raw,
            task_id=task,
        )
        text = ""
        if Path(file["file_name"]).suffix.lower() in (
            ".txt",
            ".md",
            ".csv",
            ".json",
            ".log",
            ".py",
            ".js",
            ".ts",
            ".yaml",
            ".yml",
        ):
            try:
                text = raw.decode("utf-8-sig")[:16000]
            except UnicodeError:
                pass
        ref = "attachment:" + mid
        info = {
            "url": ref,
            "content": text,
            "name": item["name"],
            "provider": peer,
            "input_id": item["id"],
        }
        with self.inbox.db() as db:
            db.execute("BEGIN IMMEDIATE")
            tx = self.repository.bind(db, account, task)
            plan = tx.plan()
            if plan and plan["state"] == "cancelled":
                raise ReadError("已取消任务不接收补料")
            if db.execute(
                "SELECT 1 FROM task_material_inputs WHERE account=? AND task=? AND message=?",
                (account, task, mid),
            ).fetchone():
                return
            db.execute(
                "INSERT INTO task_material_inputs VALUES(?,?,?,?,?,?)",
                (account, task, mid, item["id"], peer, json.dumps(info, ensure_ascii=False)),
            )
            if not plan:
                return
            data = json.loads(plan["data"])
            if item["id"] in data.get("prepared_input_ids", []):
                return
            if len(data.get("prepared_input_ids", [])) >= 5:
                raise ReadError("任务输入附件已达上限")
            data.setdefault("prepared_input_ids", []).append(item["id"])
            data["steps"].append(
                {
                    "tool": "read_doc" if text else "attachment_received",
                    "argument": ref,
                    "result": info,
                }
            )
            if text:
                data["checked"].append(ref)
            data["revision"] = data.get("revision", 0) + 1
            data["claim"] = secrets.token_urlsafe(24)
            data["step"] = 0
            data.pop("pending", None)
            if plan["state"] == "delegated":
                data["resume_after_execution"] = True
                state = "delegated"
            else:
                state = "resuming"
            tx.save_plan(data, state)
            tx.update_task(state="running", claim=data["claim"])
