"""Window-bound API. All sources and output paths are pinned by the host."""

import asyncio
import json
import os
import re
import subprocess
import threading
import uuid
from pathlib import Path

from . import reader, evaluation
from ..runtime.paths import FeishuPaths
from ..solver.container_policy import installed
from ..solver.project.delivery import bundle
from ..solver.project.testing import run
from ..agent_core.scheduling import Scheduler
from ..assistant import JobStore
import tempfile


def launch(channel="qq"):
    if channel not in ("qq", "inbox", "feishu", "sample"):
        raise ValueError()
    runtime = FeishuPaths.from_environment()
    python = runtime.application / "MaiBot/.venv/Scripts/pythonw.exe"
    if not python.is_file():
        import sys

        python = Path(sys.executable)
    subprocess.Popen(
        [str(python), "-m", "bluefish_agent.monitor", channel],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def sources():
    runtime = FeishuPaths.from_environment()
    home = runtime.application / "data/monitor"
    return home, {
        "qq": (
            runtime.application / "BlueFish/data/plugins/local.bluefish-assistant/jobs.sqlite3",
            "qq",
            False,
        ),
        "feishu": (runtime.data / "jobs/jobs.sqlite3", "feishu", False),
        "inbox": (runtime.data / "teleagent-inbox.sqlite3", "feishu", True),
        "sample": (home / "sample/jobs.sqlite3", "local", False),
    }


def restore(home, state, channel):
    config = installed(channel)
    if not config or config.image_id != state["image"]:
        raise ValueError("容器未配置或运行镜像已更换")
    raw = bundle(state, ())
    with tempfile.TemporaryDirectory() as directory:
        store = JobStore(directory)
        scheduler = Scheduler(store, lambda *_: ("isolated",), Path.home() / ".bluefish/slots")
        store.create("monitor", "restore", "本地复验")
        with scheduler.lease() as lease:
            if not store.claim(lease):
                raise ValueError("执行位忙，请稍后重试")
            for suite in (state["cases"], state.get("holdout", [])):
                for offset in range(0, len(suite), 12):
                    result = run(
                        None,
                        state={"files": state["files"], "cases": suite[offset : offset + 12]},
                        config=config,
                    )
                    if result["failures"]:
                        raise ValueError("未通过复验，已停止恢复")
    folder = home / "恢复副本"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("工程-" + uuid.uuid4().hex[:10] + ".zip")
    with path.open("xb") as out:
        out.write(raw)
    return path


class Panel:
    def __init__(self, locations=None):
        self._home, self._locations = locations or sources()
        self._lock = threading.Lock()

    def read(self, source, key="", reveal=False):
        try:
            path, channel, inbox = self._locations[source]
            if not path.is_file():
                return {"error": "该来源还没有本地记录"}
            with reader.connect(path) as db:
                rows = reader.listing(db, channel, inbox, reveal is True)
                current = next((r for r in rows if r["id"] == key), rows[0] if rows else None)
                detail = (
                    reader.detail(db, channel, inbox, current["id"], reveal is True)
                    if current
                    else {}
                )
                return dict(items=rows, selected=current["id"] if current else "", detail=detail)
        except Exception as exc:
            return {"error": "无法读取运行记录，请刷新重试", "reason": type(exc).__name__}

    def export_version(self, source, head, target):
        if not self._lock.acquire(False):
            return {"error": "已有复验或评测在运行"}
        try:
            path, channel, inbox = self._locations[source]
            if inbox or not all(re.fullmatch("[a-f0-9]{16}", x) for x in (head, target)):
                raise ValueError()
            with reader.connect(path) as db:
                versions = reader.detail(db, channel, False, head)["versions"]
                if target not in [v["id"] for v in versions]:
                    raise ValueError()
                _, snapshot = reader.version(db, channel, target)
            out = restore(self._home, snapshot, channel)
            return {"saved": str(out)}
        except Exception:
            return {"error": "恢复未完成，请检查版本归属、Docker 镜像和空闲执行位。"}
        finally:
            self._lock.release()

    def open_exports(self):
        folder = self._home / "恢复副本"
        if folder.is_dir():
            os.startfile(folder)

    def evaluate(self, again=False):
        if not self._lock.acquire(False):
            return {"error": "已有复验或评测在运行"}
        try:
            path = self._home / "checks.json"
            if not again:
                return json.loads(path.read_text("utf8")) if path.exists() else {}
            data = asyncio.run(evaluation.run())
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
            tmp.write_text(json.dumps(data), "utf8")
            tmp.replace(path)
            return data
        except Exception:
            return {"error": "评测不可用，请稍后重试"}
        finally:
            self._lock.release()


def page(channel):
    if channel not in ("qq", "feishu", "inbox", "sample"):
        channel = "qq"
    return (
        Path(__file__)
        .with_name("index.html")
        .read_text("utf-8-sig")
        .replace("__CHANNEL__", channel)
    )
