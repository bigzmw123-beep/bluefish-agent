"""Opt-in, local Docker execution. Only JSON crosses the container boundary.

The operator must pin a trusted, secret-free Linux Python image. Program output
and self-tests are untrusted observations, never independent acceptance evidence.
"""

import json
import ntpath
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from contextlib import suppress
from dataclasses import dataclass


class DockerUnavailable(ValueError):
    """The local engine, pinned image or cleanup operation is unavailable."""


class DockerLimit(ValueError):
    """The container exceeded a time, memory or output budget."""


class DockerCodeError(ValueError):
    """The model can correct its code, input, result or tests."""


class DockerCancelled(ValueError):
    """The caller cancelled this invocation."""


class _NotStarted(DockerUnavailable):
    """No client was launched, so there is no container to remove."""


@dataclass(frozen=True)
class DockerConfig:
    image_id: str

    def __post_init__(self):
        if not isinstance(self.image_id, str) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", self.image_id
        ):
            raise DockerUnavailable("请在本机配置完整的 Docker 镜像 ID")


_CODE, _TESTS, _DATA = 12000, 4000, 12000
_STREAM_LIMIT = 16384
_TIMEOUT, _CLEANUP_TIMEOUT = 20, 8

# This fixed program is an argument of the *container* Python interpreter.
# It is never evaluated on the host. Caller data is passed only on stdin.
_WORKER = r"""
import ast, contextlib, json, sys

req = json.load(sys.stdin.buffer)
env = {"data": req["data"], "data_json": json.dumps(req["data"],ensure_ascii=False), "__name__": "__main__"}
stage = "tests"
try:
    tests = ast.parse(req["tests"], filename=stage)
    if any(not isinstance(stmt, ast.Assert) for stmt in tests.body):
        reply = {"failure": "OnlyAssertions", "stage": stage, "line": 0}
    else:
        with contextlib.redirect_stdout(sys.stderr):
            stage = "code"
            exec(compile(req["code"], stage, "exec"), env)
            stage = "tests"
            exec(compile(tests, stage, "exec"), env)
        stage = "result"
        if "result" not in env:
            reply = {"failure": "MissingResult", "stage": stage, "line": 0}
        else:
            reply = {"result": env["result"], "tests_passed": len(tests.body)}
    encoded = json.dumps(reply, ensure_ascii=False, allow_nan=False).encode("utf-8")
except BaseException as exc:
    line = getattr(exc, "lineno", 0) or 0
    tb = exc.__traceback__
    while tb:
        if tb.tb_frame.f_code.co_filename == stage:
            line = tb.tb_lineno
        tb = tb.tb_next
    encoded = json.dumps({"failure": type(exc).__name__, "stage": stage, "line": line}).encode()
sys.stdout.buffer.write(encoded)
"""


def _launcher():
    if sys.platform == "win32":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        if not re.fullmatch(r"[A-Za-z]:\\[^:]+", root):
            raise _NotStarted("Windows 系统目录不可用")
        cmd = [
            ntpath.join(root, "System32", "wsl.exe"),
            "-d",
            "BlueFishDocker",
            "-u",
            "root",
            "--exec",
            "/usr/local/bin/bluefish-docker",
        ]
        env = {"SystemRoot": root, "WINDIR": root}
        cwd = root
    elif sys.platform == "linux":
        cmd, env, cwd = ["/usr/bin/docker"], {"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, "/"
    else:
        raise _NotStarted("当前平台未配置本地 Docker")
    # Do not inherit a user's Docker context or proxy credentials from config.json.
    return (
        [*cmd, "--host=unix:///var/run/docker.sock", "--config=/proc/self/bluefish-empty"],
        env,
        cwd,
    )


def _check_cancelled(cancelled):
    if cancelled is not None and cancelled():
        raise DockerCancelled("已取消容器计算")


def _cli(args, payload=b"", timeout=_TIMEOUT, *, cancelled=None):
    prefix, env, cwd = _launcher()
    try:
        proc = subprocess.Popen(
            [*prefix, *args],
            cwd=cwd,
            env=env,
            shell=False,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        raise _NotStarted("无法启动本机 Docker 客户端") from None

    # communicate() buffers arbitrary output. Drain both pipes concurrently and
    # include stdin writes in the deadline, even when WSL or the engine stalls.
    deadline = time.monotonic() + timeout
    out, err = bytearray(), bytearray()
    overflow = threading.Event()
    failed = threading.Event()

    def pump(stream, dest):
        try:
            with stream:
                if dest is None:
                    stream.write(payload)
                    return
                while chunk := stream.read1(4096):
                    if len(dest) + len(chunk) > _STREAM_LIMIT:
                        overflow.set()
                        proc.kill()
                        return
                    dest.extend(chunk)
        except OSError:
            failed.set()

    pipes = [(proc.stdout, out), (proc.stderr, err), (proc.stdin, None)]
    threads = [threading.Thread(target=pump, args=pair, daemon=True) for pair in pipes]
    try:
        for thread in threads:
            thread.start()
        while proc.poll() is None or any(thread.is_alive() for thread in threads):
            _check_cancelled(cancelled)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise DockerLimit("Docker 计算或数据传输超时")
            interval = min(remaining, 0.3)
            if proc.poll() is None:
                with suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=interval)
            else:
                for thread in threads:
                    if thread.is_alive():
                        thread.join(interval)
                        break
    finally:
        if proc.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                proc.kill()
                proc.wait(timeout=1)
    if overflow.is_set():
        raise DockerLimit("Docker 输出过大，请缩减 result 或减少打印")
    if failed.is_set() and proc.returncode == 0:
        raise DockerUnavailable("Docker 数据传输失败")
    return proc.returncode, bytes(out), bytes(err)


def _cleanup(name):
    # --rm covers a normal exit. A killed local client may leave a container
    # running inside WSL, so force removal by this call's unpredictable name.
    try:
        status, _, err = _cli(["rm", "--force", "--volumes", name], timeout=_CLEANUP_TIMEOUT)
    except ValueError:
        raise DockerUnavailable(f"无法确认容器清理，请检查 {name}") from None
    if status and b"No such container" not in err:
        raise DockerUnavailable(f"无法确认容器清理，请检查 {name}")


def _decode(output):
    try:
        message = json.loads(output.decode("utf-8"))
        json.dumps(message, allow_nan=False, ensure_ascii=False).encode("utf-8")
        if not isinstance(message, dict):
            raise TypeError
        if set(message) == {"result", "tests_passed"}:
            count = message["tests_passed"]
            if type(count) is int and 0 <= count <= _TESTS:
                return message
        stage, line, kind = message["stage"], message["line"], message["failure"]
        if (
            stage not in ("code", "tests", "result")
            or type(line) is not int
            or not 0 <= line <= _CODE
        ):
            raise ValueError
        if not re.fullmatch(r"[A-Za-z_]\w{0,60}", kind):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise DockerCodeError(
            "容器未返回有效 JSON，请仅赋值 result，不要直接写入标准输出"
        ) from None
    if kind == "MemoryError":
        raise DockerLimit("Docker 内存不足，请缩小数据规模")
    detail = {
        "NameError": "变量未定义。直接使用已解析的 data 对象，或读取原始 data_json 字符串",
        "MissingResult": "请将结果赋值给 result",
        "OnlyAssertions": "tests 仅允许 assert 语句",
        "AssertionError": "断言失败，请检查计算和预期",
    }.get(kind, kind)
    if stage == "result" and kind != "MissingResult":
        detail += "，result 必须可序列化为 JSON"
    raise DockerCodeError(stage + (f" 第 {line} 行" if line else "") + "，" + detail)


def docker_python(ctx, code, tests="", data_json="null", *, config: DockerConfig):
    if not isinstance(config, DockerConfig):
        raise DockerUnavailable("未配置本地 Docker")
    for value, size in ((code, _CODE), (tests, _TESTS), (data_json, _DATA)):
        if not isinstance(value, str) or len(value) > size:
            raise DockerCodeError("程序、测试或 JSON 输入长度超限")
    try:
        payload = json.dumps(
            {"code": code, "tests": tests, "data": json.loads(data_json)},
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (ValueError, RecursionError):
        raise DockerCodeError("请使用有效的 UTF-8 文本和有限数值 JSON") from None

    return _isolated(ctx, config, payload, _WORKER)


def _isolated(ctx, config, payload, worker, *, project=False):
    if not isinstance(config, DockerConfig):
        raise DockerUnavailable("未配置本机 Docker")
    cancelled = getattr(ctx, "cancelled", None)
    _check_cancelled(cancelled)
    name = "bluefish-solver-" + uuid.uuid4().hex
    args = [
        "run",
        "--name",
        name,
        "--rm",
        "--pull=never",
        "--interactive",
        "--network=none",
        "--read-only",
        "--ipc=none",
        "--user=65534:65534",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--no-healthcheck",
        "--cpus=1",
        "--memory=192m",
        "--memory-swap=192m",
        "--pids-limit=32",
        "--ulimit=cpu=10:10",
        "--ulimit=core=0:0",
        "--ulimit=nofile=64:64",
        "--log-driver=none",
        *(
            [
                "--tmpfs=/work:rw,nosuid,nodev,noexec,size=8m,mode=0700,uid=65534,gid=65534",
                "--workdir=/work",
            ]
            if project
            else ["--workdir=/"]
        ),
        "--entrypoint=/usr/local/bin/python3",
        config.image_id,
        "-I",
        "-B",
        "-S",
        "-X",
        "utf8",
        "-c",
        worker,
    ]
    try:
        status, output, err = _cli(args, payload, cancelled=cancelled)
        _check_cancelled(cancelled)
        if status in (137, 152):
            raise DockerLimit("Docker 超过内存或 CPU 限制")
        if status in (125, 126, 127) or (status and err):
            raise DockerUnavailable("容器未能运行，请检查本机引擎、镜像 ID 与 Python 入口")
        if status:
            raise DockerCodeError("容器程序异常退出，请检查代码")
        return _decode(output)
    except _NotStarted:
        raise
    except BaseException:
        _cleanup(name)
        raise


def tools(config: DockerConfig | None):
    if config is None:
        return []

    def run(ctx, code, tests="", data_json="null"):
        return docker_python(ctx, code, tests, data_json, config=config)

    return [
        {
            "name": "docker_python",
            "description": "在一次性离线容器中运行 Python 标准库代码和断言。无宿主文件，使用解析后的 data 对象，例如 import statistics 后 result=statistics.median(data)。result 须能转成 JSON。不要打印。每次重新运行全部代码。",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "minLength": 1, "maxLength": _CODE},
                    "tests": {
                        "type": "string",
                        "maxLength": _TESTS,
                        "description": "可选的 assert 断言。",
                    },
                    "data_json": {
                        "type": "string",
                        "maxLength": _DATA,
                        "description": "输入 JSON 文本，将自动解析为变量 data。保留原始列表或字典结构。",
                    },
                },
                "required": ["code"],
                "additionalProperties": False,
            },
            "run": run,
        }
    ]
