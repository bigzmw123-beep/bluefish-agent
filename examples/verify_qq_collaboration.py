"""Load MaiBot's actual plugin class with synthetic adapter traffic, never on_load()."""

import argparse
import asyncio
import importlib.util
import json
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from bluefish_agent.assistant import JobStore
from bluefish_agent.assistant_core import AssistantCore
from bluefish_agent.shared_sessions import Conversations
from bluefish_agent.solver import install


async def check(source, root):
    spec = importlib.util.spec_from_file_location("team_plugin", source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.ROOT = root
    plugin = module.create_plugin()
    plugin.set_plugin_config(
        {
            "plugin": {
                "config_version": "1.0.0",
                "enabled": True,
                "desktop_runtime": True,
                "owner_chat_channel": True,
            }
        }
    )
    plugin.owner_id = "owner"
    plugin.bot_id = "assistant"
    plugin.store = JobStore(root / "jobs")
    plugin.workspaces = root / "work"
    plugin.conversations = Conversations(plugin.store, plugin.workspaces)
    plugin.core = AssistantCore(plugin.store, plugin.conversations)
    desktop = AsyncMock()
    plugin.core.register("dsh_desktop", desktop)
    router = install(plugin.core, plugin.workspaces, {"api_key": "inert"}, "mock", "unit")
    plugin.remember = Mock()
    now = int(time.time())
    reads = []
    uploads = []

    async def adapter(api, action_name, params):
        assert api == "adapter.napcat.action.call"
        if action_name == "get_msg":
            data = {"sender": {"user_id": "owner"}, "time": now}
        elif action_name == "get_friend_msg_history":
            data = {
                "messages": [
                    {
                        "time": now - (5 - n),
                        "sender": {"user_id": "owner"},
                        "message": [{"type": "file", "data": {"file_id": str(n)}}],
                    }
                    for n in range(1, 4)
                ]
            }
        elif action_name == "get_file":
            reads.append(params["file_id"])
            path = root / "NapCat" / (params["file_id"] + ".csv")
            path.parent.mkdir(exist_ok=True)
            path.write_text("地区,销售额\n东," + params["file_id"] + "\n", "utf-8")
            data = {"file": str(path)}
        else:
            assert action_name == "upload_private_file" and params["user_id"] == "owner"
            uploads.append(json.loads(Path(params["file"]).read_text("utf-8")))
            data = {}
        return {"status": "ok", "retcode": 0, "data": data}

    plugin._ctx = SimpleNamespace(
        chat=SimpleNamespace(
            get_stream_by_user_id=AsyncMock(
                return_value={"platform": "qq", "user_id": "owner", "stream_id": "scope"}
            )
        ),
        api=SimpleNamespace(call=adapter),
        send=SimpleNamespace(text=AsyncMock(return_value={"sent": True, "message_id": "reply"})),
        logger=SimpleNamespace(warning=Mock()),
    )
    router.solver.choose = AsyncMock(
        side_effect=[
            (
                "plan_work",
                {
                    "action": "plan",
                    "question": "",
                    "outputs": ["summary.json"],
                    "metrics": [
                        {
                            "label": "销售额",
                            "bindings": [
                                {"source": key, "column": "销售额", "group_by": "地区"}
                                for key in ("s1", "s2")
                            ],
                        }
                    ],
                },
            ),
            ("assess_work", {"verdict": "pass", "reason": ""}),
        ]
    )
    for _ in range(2):
        result = await plugin.command(
            stream_id="scope",
            platform="qq",
            user_id="owner",
            matched_groups={
                "computer_command": "/附件任务 最近2份 按地区汇总销售额，输出 summary.json"
            },
            message={"message_id": "987", "timestamp": now},
        )
        assert result[0]
    assert len(plugin.store.list()) == 1 and reads == ["2", "3"]
    await plugin.core.run_once()
    assert plugin.store.list()[0]["state"] == "completed"
    desktop.run_job.assert_not_awaited()
    task = asyncio.create_task(plugin.notifications())
    try:
        async with asyncio.timeout(5):
            while not uploads and not task.done():
                await asyncio.sleep(0.02)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    assert len(uploads) == 1 and uploads[0]["metrics"][0]["overall"]["sum"] == 5
    assert plugin.ctx.send.text.await_count and all(
        call.args[1] == "scope" for call in plugin.ctx.send.text.await_args_list
    )
    print(
        json.dumps(
            {
                "selected": len(reads),
                "jobs": len(plugin.store.list()),
                "mock_uploads": len(uploads),
                "real_messages": 0,
                "desktop_calls": 0,
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--plugin", type=Path, default=Path("integrations/maibot_assistant/plugin.py")
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        asyncio.run(check(args.plugin.resolve(), Path(directory)))
