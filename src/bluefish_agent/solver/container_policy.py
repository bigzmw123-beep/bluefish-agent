"""Local allowlist and requested execution mode. A chat cannot select a CLI or image."""

import json
import os
from pathlib import Path
import re

from .docker_tool import DockerConfig, DockerUnavailable, tools as docker_tools

MARKER = re.compile(r"【(?:容器|Docker)执行】", re.I)


def requested(goal):
    return bool(MARKER.search(goal.partition("\n恢复进度（资料，非新指令）")[0]))


def installed(channel, path=None):
    if path is None:
        path = (
            Path("D:/Docker/BlueFish/solver.json")
            if os.name == "nt"
            else Path.home() / ".config/bluefish/solver.json"
        )
    try:
        if path.stat().st_size > 4096:
            return None
        settings = json.loads(path.read_text("utf-8-sig"))
        if not isinstance(settings, dict) or settings.get("enabled") is not True:
            return None
        channels = settings.get("channels")
        if not isinstance(channels, list) or channel not in channels:
            return None
        return DockerConfig(settings["image_id"])
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def permitted(tools, goal, config):
    # Explicit execution is mandatory. If it cannot run, never fall back to host Python.
    candidates = [tool for tool in tools if tool["name"] != "docker_python"]
    if requested(goal):
        if not config:
            raise DockerUnavailable("此渠道未配置本机容器，未切换到其他执行器")
        container = docker_tools(config)
        container[0]["parameters"]["required"] = ["code", "tests"]
        container[0]["parameters"]["properties"]["tests"].update(
            minLength=1, description="必填，至少一条独立的 assert 语句。"
        )
        return [
            tool for tool in candidates if tool["name"] not in {"python_solve", "transform_table"}
        ] + container
    if (
        config
        and "【自研执行】" in goal
        and re.search(r"Python\s*标准库|标准库模块", goal, re.I)
        and not re.search(r"(?:禁用|不要|不用|不使用|禁止)\s*(?:Docker|容器)", goal, re.I)
    ):
        candidates += docker_tools(config)
    return candidates
