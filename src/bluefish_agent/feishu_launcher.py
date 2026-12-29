"""Desktop lifecycle controls; task execution stays in a separate process."""

import os
from pathlib import Path
import queue
import subprocess
import threading
import tkinter as tk
from tkinter import ttk

from .feishu_reader import private_root
from .feishu_theme import setup_personal_workspace
from .runtime.desktop_service import inspect_service, start_service, stop_service, log_path


def main():
    root = tk.Tk()
    root.title("飞书个人助理 · 启动中心")
    root.geometry("720x640")
    root.minsize(700, 590)
    identity = setup_personal_workspace(root)
    identity.set("个人飞书 → 肥鱼任务核心 → 原会话回复")
    panel = ttk.Frame(root, padding=24)
    panel.pack(fill="both", expand=True, padx=16, pady=16)
    status = tk.StringVar(value="正在检查服务状态……")
    detail = tk.StringVar(value="")
    ttk.Label(panel, textvariable=status, font=("Microsoft YaHei UI", 18, "bold")).pack(anchor="w")
    ttk.Label(panel, textvariable=detail, wraplength=610).pack(anchor="w", pady=(6, 20))
    row = ttk.Frame(panel)
    row.pack(fill="x", pady=10)
    work = Path(__file__).resolve().parents[3] / "work"
    results = queue.Queue()
    busy = False
    pending_action = None

    def job(action=None):
        nonlocal busy, pending_action
        if busy:
            if action:
                pending_action = action
                status.set("正在检查，随后启动……" if action == "start" else "正在检查，随后停止……")
            return
        busy = True
        if action:
            status.set("正在启动……" if action == "start" else "正在停止……")

        def run():
            try:
                operation = {"start": start_service, "stop": stop_service}.get(
                    action, inspect_service
                )
                results.put((operation(), None))
            except Exception as exc:
                results.put(
                    (
                        None,
                        str(exc)
                        if isinstance(exc, RuntimeError)
                        else "服务操作或查询超时，请刷新状态",
                    )
                )

        threading.Thread(target=run, daemon=True).start()

    ttk.Button(row, text="启动自动接单", command=lambda: job("start")).pack(
        side="left", padx=(0, 12)
    )
    ttk.Button(row, text="停止自动接单", command=lambda: job("stop")).pack(
        side="left", padx=(0, 12)
    )
    ttk.Button(row, text="刷新状态", command=job).pack(side="left")

    def open_workspace():
        script = work / "start_feishu_reader.ps1"
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    ttk.Button(panel, text="打开个人工作台（消息 / 文档 / 发消息）", command=open_workspace).pack(
        fill="x", pady=(16, 8)
    )
    from .monitor.desktop import launch

    views = ttk.Frame(panel)
    views.pack(fill="x", pady=8)
    ttk.Button(views, text="打开任务中心", command=lambda: launch("inbox")).pack(
        side="left", expand=True, fill="x", padx=(0, 8)
    )
    ttk.Button(views, text="打开运行目录", command=lambda: os.startfile(private_root())).pack(
        side="left", expand=True, fill="x"
    )

    def open_logs():
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        os.startfile(path if path.exists() else path.parent)

    ttk.Button(panel, text="查看启动日志", command=open_logs).pack(fill="x", pady=4)
    ttk.Label(
        panel,
        text="接单规则：同组织成员默认允许，外部联系人关闭。\n同事发给你的私聊以 /任务 开头，约3秒起查询，限流时自动放慢。\n停止会中断正在执行的任务；关闭本窗口不会停止后台服务。",
        wraplength=610,
    ).pack(anchor="w", pady=12)

    def drain():
        nonlocal busy, pending_action
        try:
            while True:
                value, error = results.get_nowait()
                busy = False
                if error:
                    status.set("状态未确认")
                    detail.set(error)
                else:
                    pids, metadata = value
                    if not pids:
                        status.set("已停止")
                        detail.set("点击启动后，肥鱼会在后台接收飞书任务。")
                    elif not metadata.get("ready"):
                        status.set("进程已启动 · 等待服务就绪")
                        detail.set("正在初始化登录与任务组件；若持续无响应，请查看启动日志。")
                    elif metadata.get("error"):
                        status.set("服务运行中 · 需要检查")
                        detail.set("最近一次检查：" + str(metadata["error"]))
                    else:
                        status.set("自动接单运行中")
                        detail.set(
                            f"收件与执行独立运行 · 查询周期 {metadata.get('poll_interval', 3):g} 秒 · 最近收件耗时 {metadata.get('receive_duration', 0):g} 秒"
                        )
                        if metadata.get("architecture") == "multiagent":
                            detail.set(
                                detail.get() + "\n多智能体协作：资料检索 · 同事沟通 · 电脑执行"
                            )
                        counts = metadata.get("task_states", {})
                        detail.set(
                            detail.get()
                            + f"\n等待同事 {counts.get('waiting', 0)} · 等待权限 {counts.get('waiting_permission', 0)} · 待澄清 {counts.get('needs_clarification', 0)} · 待分享授权 {counts.get('needs_sharing', 0)} · 需检查 {counts.get('needs_attention', 0)}"
                        )
        except queue.Empty:
            pass
        if not busy and pending_action:
            action, pending_action = pending_action, None
            job(action)
        root.after(150, drain)

    def refresh():
        job()
        root.after(5000, refresh)

    drain()
    refresh()
    root.mainloop()


if __name__ == "__main__":
    main()
