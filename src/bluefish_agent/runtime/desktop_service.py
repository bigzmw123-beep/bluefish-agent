"""Desktop lifecycle without shell scripts or inherited output pipes."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .paths import FeishuPaths


def service_processes():
    command = (
        "@(Get-CimInstance Win32_Process | Where-Object { "
        "$_.Name -in @('python.exe','pythonw.exe') -and "
        "$_.CommandLine -match 'bluefish_agent[.]feishu_agent(\\s|$)' "
        "} | Select-Object -ExpandProperty ProcessId) | ConvertTo-Json -Compress"
    )
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", command],
        capture_output=True,
        text=True,
        timeout=15,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        raise RuntimeError("无法查询服务进程")
    value = json.loads(result.stdout.strip() or "[]")
    return value if isinstance(value, list) else [value]


def log_path():
    return FeishuPaths.from_environment().data / "logs" / "desktop-service.log"


def inspect_service():
    pids = service_processes()
    metadata = {}
    try:
        metadata = json.loads(
            (FeishuPaths.from_environment().data / "status.json").read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        pass
    metadata["ready"] = bool(pids) and time.time() - metadata.get("heartbeat", 0) < 30
    return pids, metadata


def start_service(timeout=25):
    if service_processes():
        return inspect_service()
    path = log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    source = str(Path(__file__).resolve().parents[2])
    environment["PYTHONPATH"] = os.pathsep.join(
        p for p in (source, environment.get("PYTHONPATH", "")) if p
    )
    started = time.time()
    with path.open("ab") as output:
        output.write(("\n--- " + time.strftime("%Y-%m-%d %H:%M:%S") + " ---\n").encode())
        output.flush()
        process = subprocess.Popen(
            [sys.executable, "-m", "bluefish_agent.feishu_agent"],
            cwd=source,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            close_fds=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if process.poll() is not None:
            tail = path.read_bytes()[-3000:].decode("utf-8", "replace")
            raise RuntimeError("启动失败，日志：" + str(path) + "\n" + tail)
        try:
            metadata = json.loads((path.parent.parent / "status.json").read_text("utf-8"))
            if metadata.get("heartbeat", 0) >= started:
                return inspect_service()
        except (OSError, ValueError):
            pass
        time.sleep(0.25)
    value = inspect_service()
    value[1]["ready"] = False
    return value


def stop_service():
    for pid in service_processes():
        subprocess.run(
            ["taskkill.exe", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    value = inspect_service()
    if value[0]:
        raise RuntimeError("服务尚未退出，请刷新状态；正在执行的任务可能仍在结束。")
    return value
