"""Read a bound commit only. Produce and replay a patch away from both worktrees."""

import os
import re
import subprocess
import tempfile
from pathlib import Path

from ...repository_delivery import Repositories

PATH = re.compile(r"(?:[a-zA-Z_][\w-]*/)*[a-zA-Z_][\w-]*\.py", re.ASCII)
PRIVATE = re.compile(
    r"(?i)credential|secret|password|api_?key|(^|/)(?:venv|node_modules|vendor|dist|build|migrations)/"
)
FORBIDDEN = re.compile(r"(?i)^(?:con|prn|aux|nul|com\d|lpt\d)$")


class RepoError(ValueError):
    pass


def git(path, *args, body=b""):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        GIT_NO_REPLACE_OBJECTS="1",
    )
    try:
        return subprocess.run(
            [
                "git",
                "-C",
                str(path),
                "-c",
                "core.autocrlf=false",
                "-c",
                "core.fsmonitor=false",
                *args,
            ],
            input=body,
            capture_output=True,
            timeout=25,
            env=env,
            check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise RepoError("Git 快照或补丁复验失败") from exc


def current(worker, job, project, binding):
    try:
        repos = Repositories(worker.store, worker.root)
        record, path = repos.checked(job["scope"], project)
        dirty = repos.git(path, "status", "--porcelain", "--untracked-files=normal")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise RepoError("请检查当前项目的仓库授权和工作副本") from exc
    if binding != record or dirty:
        raise RepoError("工作副本授权已变化或有未提交的修改，请先核对")
    return path, git(path, "rev-parse", "--verify", "HEAD^{commit}").decode().strip()


def read(path, commit):
    items = {}
    size = 0
    seen = set()
    for entry in git(path, "ls-tree", "-rlz", commit).split(b"\0"):
        if not entry:
            continue
        meta, raw = entry.split(b"\t", 1)
        mode, _kind, oid, n = meta.split()
        name = raw.decode("utf8", "replace")
        if not name.endswith(".py") or PRIVATE.search(name):
            continue
        if (
            mode not in (b"100644", b"100755")
            or not PATH.fullmatch(name)
            or name.casefold() in seen
            or len(name) > 175
            or any(FORBIDDEN.fullmatch(part) for part in name[:-3].split("/"))
        ):
            raise RepoError("存在不支持的 Python 路径、链接或大小写冲突")
        seen.add(name.casefold())
        size += int(n)
        if len(seen) > 600 or size > 4_000_000 or int(n) > 300000:
            raise RepoError("当前仅支持 600 个文件、4MB 以内的 Python 源码")
        items[name] = (oid, int(n))
    if not items:
        raise RepoError("授权仓库未找到 Python 源码")
    data = git(path, "cat-file", "--batch", body=b"".join(x + b"\n" for x, _ in items.values()))
    files = {}
    pos = 0
    for name, (oid, n) in items.items():
        end = data.index(b"\n", pos)
        if data[pos:end].split() != [oid, b"blob", str(n).encode()]:
            raise RepoError("Git 文件读取校验失败")
        files[name] = data[end + 1 : end + 1 + n].decode("utf8")
        pos = end + 2 + n
    return files


def patch(original, changes):
    # The temporary repo only contains ordinary Python files. No hooks, attributes or checkout.
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        git(root, "init", "-q", "--template=")
        for name in changes:
            if name not in original or not PATH.fullmatch(name):
                raise RepoError("补丁路径不在源码清单中")
            p = root / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(original[name].encode())
        git(root, "add", "--", ".")
        for name, source in changes.items():
            (root / name).write_bytes(source.encode())
        diff = git(root, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--")
        if not diff or len(diff) > 96000:
            raise RepoError("补丁为空或超出交付大小")
        for name in changes:
            (root / name).write_bytes(original[name].encode())
        git(root, "apply", "--check", "-", body=diff)
        git(root, "apply", "-", body=diff)
        if any((root / k).read_bytes() != v.encode() for k, v in changes.items()):
            raise RepoError("补丁重放后与验收源码不一致")
        return diff
