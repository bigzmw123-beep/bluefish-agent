"""The chat adapter must never guess how many earlier files were intended."""

import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bluefish_agent.assistant import JobStore
from bluefish_agent.qq_task_inputs import collect_recent, file_count, recent


class AttachmentTests(unittest.IsolatedAsyncioTestCase):
    def test_only_explicit_count_prefix_changes_default(self):
        for text, n in [
            ("只看最近2份", 1),
            ("汇总过去3个月", 1),
            ("最近2份 按部门算", 2),
            ("刚发的两张表", 2),
            ("【自主协作】最近 5 个文件", 5),
            ("续办 0123456789abcdef 最近三份", 3),
        ]:
            self.assertEqual(file_count(text), n)
        for text in ("最近6份", "最近零份", "最近十份", "最近0份"):
            with self.assertRaises(ValueError):
                file_count(text)

    def message(self, name, stamp, seq=0, owner="me", kind="private"):
        return {
            "time": stamp,
            "message_seq": seq,
            "sender": {"user_id": owner},
            "message_type": kind,
            "message": [{"type": "file", "data": {"file_id": name, "name": name}}],
        }

    def test_precise_command_window_and_sequence_cutoff(self):
        history = [
            self.message("after", 101),
            self.message("a", 80),
            self.message("a", 80),
            self.message("late", 100, 15),
            self.message("b", 100, 10),
            self.message("stranger", 99, owner="other"),
            self.message("group", 99, kind="group"),
            self.message("old", -201),
        ]
        self.assertEqual([m["name"] for m in recent(history, "me", 100, 2, 11)], ["a", "b"])
        with self.assertRaises(ValueError):
            recent(history, "me", 100, 3, 11)
        with self.assertRaises(ValueError):
            recent([self.message("first", 1), self.message("second", 1)], "me", 2, 1, 0)

    async def test_batch_read_dedup_and_same_request_key(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = JobStore(root / "jobs")
            cache = root / "NapCat"
            cache.mkdir()
            seen = []
            now = time.time() - 500

            async def adapter(api, action_name, params):
                if action_name == "get_msg":
                    data = {"sender": {"user_id": "me"}, "time": now}
                elif action_name == "get_friend_msg_history":
                    data = {
                        "messages": [
                            self.message("b.csv", now - 2),
                            self.message("c.csv", now + 20),
                            self.message("a.csv", now - 3),
                            self.message("d.csv", now - 30),
                        ]
                    }
                else:
                    name = params["file_id"]
                    seen.append(name)
                    path = cache / name
                    path.write_text("a\n1\n", "utf-8")
                    data = {"file": str(path)}
                return {"status": "ok", "data": data}

            ctx = SimpleNamespace(api=SimpleNamespace(call=adapter))

            async def read():
                return await collect_recent(
                    ctx, store, "scope", "me", root, request_key="55", count=2
                )

            inputs = await read()
            self.assertEqual(seen, ["a.csv", "b.csv"])
            self.assertEqual(inputs, await read())
            with store.db() as db:
                self.assertEqual(db.execute("select count(*) from task_inputs").fetchone()[0], 2)

    async def test_insufficient_candidates_do_not_download_or_save(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = JobStore(root / "jobs")
            call = AsyncMock(
                return_value={
                    "status": "ok",
                    "data": {"messages": [self.message("a", time.time() - 1)]},
                }
            )
            ctx = SimpleNamespace(api=SimpleNamespace(call=call))
            with self.assertRaisesRegex(ValueError, "需要 2 份"):
                await collect_recent(ctx, store, "scope", "me", root, count=2)
            call.assert_awaited_once()
            with store.db() as db:
                self.assertEqual(db.execute("select count(*) from task_inputs").fetchone()[0], 0)
