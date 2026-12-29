"""Collect the exact number of recent, owner-sent private files requested by the user."""

import os
import re
import time
from pathlib import Path

from .task_context import MAX_INPUT, save_input

COUNT = re.compile(r"^(?:最近|刚发的?)\s*([0-9零一二两三四五六七八九十]+)\s*(?:份|个文件|张表)")
NUMERALS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5}


def file_count(task):
    text = re.sub(
        r"^(?:/附件任务\s+)?(?:续办\s+[a-f0-9]{16}[：:\s]+)?(?:【自主协作】\s*)?", "", task.strip()
    )
    found = COUNT.match(text)
    if not found:
        return 1
    raw = found[1]
    count = int(raw) if raw.isdecimal() and len(raw) <= 2 else NUMERALS.get(raw)
    if count not in range(1, 6):
        raise ValueError("一次只能处理最近 1 到 5 份文件")
    return count


def owner_message(message, owner):
    sender = message.get("sender") or {}
    return (
        str(sender.get("user_id") or message.get("user_id")) == str(owner)
        and message.get("message_type", "private") == "private"
        and not message.get("group_id")
    )


def recent(messages, owner, anchor, count, command_seq):
    candidates = {}
    for index, message in enumerate(messages):
        if not owner_message(message, owner):
            continue
        stamp = float(message.get("time") or 0)
        if not 0 <= anchor - stamp <= 300:
            continue
        seq = int(message.get("message_seq") or 0)
        if command_seq and seq and seq >= command_seq:
            continue
        segments = message.get("message", [])
        if not isinstance(segments, list):
            continue
        for part, segment in enumerate(segments):
            if not isinstance(segment, dict) or segment.get("type") != "file":
                continue
            data = segment.get("data") or {}
            if not isinstance(data, dict) or not data.get("file_id"):
                continue
            key = str(data["file_id"])
            order = (stamp, seq, index, part)
            if key not in candidates or candidates[key][0] < order:
                candidates[key] = (order, data)
    ordered = sorted(candidates.values(), key=lambda x: x[0])
    if len(ordered) < count:
        raise ValueError(f"本私聊五分钟内找到 {len(ordered)} 份文件，需要 {count} 份，请补发后再试")
    if len(ordered) > count and ordered[-count - 1][0][:2] == ordered[-count][0][:2]:
        raise ValueError("同一时间有多份附件，无法确认范围，请指定份数或重新发送")
    return [item[1] for item in ordered[-count:]]


def read_cache(root, detail, meta):
    source = Path(str(detail.get("file") or "")).resolve()
    roots = [
        Path(root) / "NapCat",
        Path.home() / "Documents/Tencent Files/NapCat",
        Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Temp",
        Path(os.environ.get("APPDATA", str(Path.home() / "AppData/Roaming"))) / "Tencent",
    ]
    if not any(source.is_relative_to(r.resolve()) for r in roots) or not source.is_file():
        raise ValueError("QQ附件缓存不在已授权目录，请检查本机NapCat缓存路径")
    with source.open("rb") as handle:
        raw = handle.read(MAX_INPUT + 1)
    if len(raw) > MAX_INPUT:
        raise ValueError("QQ附件超过10MB")
    return str(detail.get("file_name") or meta.get("name") or source.name), raw


async def collect_recent(ctx, store, scope, owner, root, *, request_key="", count=1):
    if type(count) is not int or not 1 <= count <= 5:
        raise ValueError("一次只能处理最近 1 到 5 份文件")

    async def call(action, params):
        value = await ctx.api.call("adapter.napcat.action.call", action_name=action, params=params)
        if not isinstance(value, dict) or value.get("status") != "ok":
            raise ValueError("QQ文件接口未确认成功")
        return value.get("data") or {}

    anchor = time.time()
    seq = 0
    if request_key and request_key.lstrip("-").isdigit():
        command = await call("get_msg", {"message_id": request_key})
        if not owner_message(command, owner):
            raise ValueError("原始附件任务消息不属于管理员私聊")
        anchor = float(command.get("time") or 0)
        seq = int(command.get("message_seq") or 0)
        if not -5 <= time.time() - anchor <= 1800:
            raise ValueError("原始任务已超过30分钟，请重新交办附件任务")
    history = await call("get_friend_msg_history", {"user_id": owner, "count": 20})
    selected = recent(history.get("messages", []), owner, anchor, count, seq)
    files = []
    for meta in selected:
        detail = await call("get_file", {"file_id": str(meta["file_id"])})
        files.append(read_cache(root, detail, meta))
    if len({Path(name).name.casefold() for name, _ in files}) != len(files):
        raise ValueError("选中的附件同名，请分别命名后重新提交")
    return [save_input(store, scope, name, raw, task_id=request_key or None) for name, raw in files]


async def collect(ctx, store, scope, owner, root, request_key=""):
    return (await collect_recent(ctx, store, scope, owner, root, request_key=request_key))[0]
