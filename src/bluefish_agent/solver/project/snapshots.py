"""Private, append-only Git refs for verified sources. No checkout or remote."""

import os
import re
import shutil
import subprocess
from pathlib import Path

from ...assistant import confined
from .contract import module_name


def snapshot(directory, root, key, files, base="", created=946684800):
    if not all(re.fullmatch("[0-9a-f]{16}", x) for x in (root, key)):
        raise ValueError("无效的工程编号")
    if base and not re.fullmatch("[0-9a-f]{40}", base):
        raise ValueError("无效的父版本")
    git = shutil.which("git")
    if not git:
        raise ValueError("本机缺少 Git，已保留验收快照")
    path = confined(directory, Path(directory) / "versions" / (root + ".git"))
    path.mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(
        GIT_CONFIG_NOSYSTEM="1",
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_TERMINAL_PROMPT="0",
        GIT_AUTHOR_NAME="BlueFish",
        GIT_COMMITTER_NAME="BlueFish",
        GIT_AUTHOR_EMAIL="local@bluefish.invalid",
        GIT_COMMITTER_EMAIL="local@bluefish.invalid",
        GIT_AUTHOR_DATE=f"@{int(created)} +0000",
        GIT_COMMITTER_DATE=f"@{int(created)} +0000",
    )

    def call(*args, body=b""):
        try:
            return (
                subprocess.run(
                    [git, "-c", "core.hooksPath=" + os.devnull, *args],
                    cwd=path,
                    input=body,
                    capture_output=True,
                    env=env,
                    timeout=10,
                    check=True,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                .stdout.decode("utf-8")
                .strip()
            )
        except (OSError, subprocess.SubprocessError, UnicodeError) as exc:
            raise ValueError("工程 Git 快照校验失败") from exc

    if not (path / "HEAD").exists():
        call("init", "--quiet", "--bare", "--template=", "--object-format=sha1", ".")
    entries = []
    for name, source in sorted(files.items()):
        module_name(name)
        oid = call("hash-object", "-w", "--stdin", body=source.encode())
        entries.append(f"100644 blob {oid}\t{name}\n")
    tree = call("mktree", body="".join(entries).encode())
    commit = call(
        "commit-tree", tree, *(["-p", base] if base else []), body=f"Verified {key}\n".encode()
    )
    ref = "refs/heads/v-" + key
    old = call("for-each-ref", "--format=%(objectname)", ref)
    if old and old != commit:
        raise ValueError("版本编号已绑定其他源码")
    if not old:
        call("update-ref", ref, commit, "0" * 40)
    if call("rev-parse", "--verify", ref) != commit:
        raise ValueError("本地工程版本写入失败")
    stats = []
    if base:
        for entry in call(
            "diff", "--numstat", "--no-ext-diff", "--no-renames", base, commit, "--"
        ).splitlines():
            added, removed, name = entry.split("\t")
            stats.append(dict(module=module_name(name), added=int(added), removed=int(removed)))
    return commit, stats
