"""Presentation only: shared desktop palette and personal identity header."""
import tkinter as tk
from tkinter import ttk


def setup_personal_workspace(root):
    root.configure(background="#f2f5fa")
    root.option_add("*Font", "{Microsoft YaHei UI} 10")
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("TFrame", background="#ffffff")
    style.configure("TLabel", background="#ffffff", foreground="#334155", padding=(0, 3))
    style.configure("TButton", font=("Microsoft YaHei UI", 10), background="#edf3ff",
                    foreground="#254a9b", borderwidth=0, padding=(14, 9))
    style.map("TButton", background=[("active", "#dce8ff"), ("pressed", "#cbdcff")])
    style.configure("TEntry", padding=8, fieldbackground="#f8fafc", bordercolor="#dce3ed")
    style.configure("TCheckbutton", background="#ffffff", foreground="#475569", padding=6)
    style.configure("TNotebook", background="#f2f5fa", borderwidth=0, tabmargins=(0, 4, 0, 0))
    style.configure("TNotebook.Tab", padding=(24, 11), background="#e8edf5", foreground="#64748b")
    style.map("TNotebook.Tab", background=[("selected", "#ffffff")], foreground=[("selected", "#245bcc")])
    root.option_add("*Text.background", "#f8fafc")
    root.option_add("*Text.foreground", "#25344a")
    root.option_add("*Text.relief", "flat")
    root.option_add("*Text.padX", 14)
    root.option_add("*Text.padY", 12)
    root.option_add("*Listbox.background", "#f8fafc")
    root.option_add("*Listbox.foreground", "#334155")
    root.option_add("*Listbox.selectBackground", "#dbe8ff")
    root.option_add("*Listbox.selectForeground", "#1e429f")
    root.option_add("*Listbox.relief", "flat")
    root.option_add("*Listbox.borderWidth", 0)
    header = tk.Frame(root, background="#182b4d", padx=24, pady=18)
    header.pack(fill="x")
    tk.Label(header, text="蓝色大肥鱼  /  个人工作台", background="#182b4d", foreground="white",
             font=("Microsoft YaHei UI", 20, "bold")).pack(anchor="w")
    identity = tk.StringVar(value="正在确认当前成员身份……")
    tk.Label(header, textvariable=identity, background="#182b4d", foreground="#bacbea",
             font=("Microsoft YaHei UI", 10)).pack(anchor="w", pady=(8, 0))
    return identity
