"""Local Chinese read-only connection tester. No HTTP server required."""
from pathlib import Path
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk
from .feishu_documents import FeishuDocuments
from .feishu_theme import setup_personal_workspace
from .feishu_sender import FeishuSender, SendingCLI
from tkinter import messagebox
import uuid
from .feishu_reader import FeishuReader, LarkCLI, ReadError, private_root, resource_keys


def main():
    root = tk.Tk()
    root.title("蓝色大肥鱼 · 个人工作台")
    root.geometry("1160x900")
    root.minsize(1060, 800)
    identity = setup_personal_workspace(root)
    tabs = ttk.Notebook(root)
    tabs.pack(fill="both", expand=True, padx=10, pady=8)
    chat_tab, doc_tab, guide_tab = (ttk.Frame(tabs) for _ in range(3))
    tabs.add(chat_tab, text="会话")
    tabs.add(doc_tab, text="文档")
    tabs.add(guide_tab, text="接入说明")
    send_tab = ttk.Frame(tabs)
    tabs.insert(2, send_tab, text="发消息")
    executable = Path(os.environ.get("BLUEFISH_LARK_CLI", "D:/QQ-AI/tools/feishu-cli/node_modules/@larksuite/cli/bin/lark-cli.exe"))
    reader = FeishuReader(LarkCLI(executable, private_root()), private_root())
    out = queue.Queue()
    busy = False
    watching = False
    target = None
    results, messages, resources = [], [], []
    state = tk.StringVar(value="请先完成授权，再点击检查登录。只读取你选择的会话。")
    keyword = tk.StringVar()
    people = tk.BooleanVar(value=True)
    ttk.Label(chat_tab, textvariable=state, wraplength=880).pack(fill="x", padx=12, pady=10)
    toolbar = ttk.Frame(chat_tab)
    toolbar.pack(fill="x", padx=12)

    def job(work, done):
        nonlocal busy
        if busy:
            return
        busy = True
        state.set("正在读取，请稍候……")
        def run():
            try:
                out.put((done, work(), None))
            except ReadError as exc:
                out.put((done, None, str(exc)))
            except Exception:
                out.put((done, None, "本地处理异常，请检查配置；没有发送消息"))
        threading.Thread(target=run, daemon=True).start()

    def logged(value):
        state.set("已验证登录：" + value[1])
        identity.set("当前成员：" + value[1] + "   ·   以本人身份操作   ·   数据保存在本机")
    ttk.Button(toolbar, text="检查登录", command=lambda: job(reader.cli.account, logged)).pack(side="left")
    ttk.Button(toolbar, text="打开本地数据目录", command=lambda: os.startfile(private_root())).pack(side="left", padx=8)
    ttk.Entry(toolbar, textvariable=keyword, width=26).pack(side="left")
    ttk.Checkbutton(toolbar, text="搜索聊过天的同事（不勾选则搜群）", variable=people).pack(side="left")
    listing = tk.Listbox(chat_tab, height=6, exportselection=False)
    listing.pack(fill="x", padx=12, pady=8)

    def searched(value):
        nonlocal results
        results = value
        listing.delete(0, "end")
        for row in results:
            listing.insert("end", row["name"])
        state.set(f"找到 {len(results)} 个会话；请选择一个。结果可能仅为一页，可缩小关键词。")
    ttk.Button(chat_tab, text="列出已有会话（包含单聊和群聊）",
               command=lambda: job(reader.joined_chats, searched)).pack(fill="x", padx=12)
    def search():
        query, is_people = keyword.get(), people.get()
        job(lambda: reader.search(query, is_people), searched)
    ttk.Button(toolbar, text="搜索", command=search).pack(side="left", padx=8)
    buttons = ttk.Frame(chat_tab)
    buttons.pack(fill="x", padx=12)
    transcript = tk.Text(chat_tab, height=17, wrap="word", state="disabled")
    transcript.pack(fill="both", expand=True, padx=12, pady=8)
    attachments = tk.Listbox(chat_tab, height=4, exportselection=False)
    attachments.pack(fill="x", padx=12)

    def display(value):
        nonlocal messages, resources
        stats, messages = value
        resources = []
        transcript.configure(state="normal")
        transcript.delete("1.0", "end")
        attachments.delete(0, "end")
        for message in reversed(messages):
            sender = message.get("sender", {})
            name = sender.get("name", "未知发言人") if isinstance(sender, dict) else "未知发言人"
            content = "[已撤回]" if message.get("deleted") else str(message.get("content", ""))
            transcript.insert("end", f"{name} · {message.get('create_time', '')}\n{content}\n\n")
            for kind, key in resource_keys(message):
                resources.append((message["message_id"], kind, key))
                attachments.insert("end", f"第{len(resources)}个附件 · {'图片' if kind == 'image' else '文件'} · {name}")
        transcript.configure(state="disabled")
        state.set(f"本轮读取 {stats['fetched']} 条，新增 {stats['new']} 条。已存本机；显示最近保存的200条。")

    def sync():
        if target is None:
            state.set("请先选中搜索结果并点击读取")
            return
        selected = dict(target)
        def work():
            reader.add(selected["chat_id"], selected["name"])
            stats = reader.sync(selected["chat_id"])
            return stats, reader.messages(selected["chat_id"])
        job(work, display)

    def select_read():
        nonlocal target, watching
        if busy:
            return
        selected = listing.curselection()
        if not selected:
            state.set("请先选择搜索结果")
            return
        watching = False
        target = dict(results[selected[0]])
        sync()

    def watch():
        nonlocal watching
        if target is None:
            state.set("请先读取一个选定会话")
            return
        watching = True
        state.set("已开启：每60秒增量读取当前选定会话")

    def stop():
        nonlocal watching
        watching = False
        state.set("已停止后续定时读取；正在进行的请求会完成并保存")

    def download():
        selected = attachments.curselection()
        if not selected or target is None:
            state.set("请先选择一个附件")
            return
        mid, kind, key = resources[selected[0]]
        chat = target["chat_id"]
        job(lambda: reader.download(chat, mid, kind, key),
            lambda value: state.set(f"附件已下载：{value['size']} 字节；文件位于本地数据目录的 attachments 中"))

    ttk.Button(buttons, text="读取所选（首次最近24小时）", command=select_read).pack(side="left")
    ttk.Button(buttons, text="再次增量读取", command=sync).pack(side="left", padx=8)
    ttk.Button(buttons, text="每分钟持续读取", command=watch).pack(side="left")
    ttk.Button(buttons, text="停止持续读取", command=stop).pack(side="left", padx=8)
    ttk.Button(chat_tab, text="下载所选附件并核对文件摘要", command=download).pack(pady=8)
    ttk.Label(chat_tab, text="消息和附件仅保存在本机，不交给模型，不自动发送消息。附件以安全文件名保存，不自动打开。", wraplength=880).pack(pady=6)

    document_url = tk.StringVar()
    ttk.Label(doc_tab, text="粘贴你有权访问的飞书文档或知识库链接").pack(anchor="w", padx=12, pady=12)
    ttk.Entry(doc_tab, textvariable=document_url).pack(fill="x", padx=12)
    doc_state = tk.StringVar(value="尚未读取文档；权限不足会提示，不会更改原文档")
    ttk.Label(doc_tab, textvariable=doc_state, wraplength=950).pack(fill="x", padx=12, pady=8)
    doc_buttons = ttk.Frame(doc_tab)
    doc_buttons.pack(fill="x", padx=12)
    doc_content = tk.Text(doc_tab, wrap="word", state="disabled")
    doc_content.pack(fill="both", expand=True, padx=12, pady=12)
    documents = FeishuDocuments(reader.cli, private_root())

    def show_document(value):
        doc_content.configure(state="normal")
        doc_content.delete("1.0", "end")
        doc_content.insert("end", value["content"])
        doc_content.configure(state="disabled")
        doc_state.set("已读取并保存本地快照：" + value["path"])
        state.set("文档读取成功")

    def read_document(outline):
        url = document_url.get()
        doc_state.set("正在读取；失败原因将在下方显示")
        job(lambda: documents.fetch(url, outline), show_document)

    ttk.Button(doc_buttons, text="读取目录", command=lambda: read_document(True)).pack(side="left")
    ttk.Button(doc_buttons, text="读取全文", command=lambda: read_document(False)).pack(side="left", padx=8)
    ttk.Label(doc_tab, textvariable=state, wraplength=950).pack(fill="x", padx=12, pady=8)
    guide = tk.Text(guide_tab, wrap="word", padx=16, pady=16)
    guide.pack(fill="both", expand=True)
    guide.insert("end", """普通成员授权

不是只有组织创建者才能授权。请管理员检查：
① 应用已发布并审批通过；② 可用范围包含待授权成员；
③ 用户身份读取权限已开通；④ 成员在正确组织下分别扫码授权。
创建应用、配置权限的管理员操作，与普通成员扫码授权是两件事。
没有这些配置时，反复扫码无法解决；本界面不会自动扩大应用可用范围。
目前同一台电脑使用当前登录成员；不同成员建议各自在本机授权，不共用令牌。

跨组织会话

已实测：同组织联系人发送成功；外部联系人发送被平台拒绝。
用户身份的跨组织单聊发送不能保证可用，不反复重试或换身份代发。
外部群的读取、发送分别受组织策略、群权限和应用能力约束，需要单独实测。
官方对外共享机器人是另一条路径：可能要求认证、管理员审批及功能开放；
外部用户先与机器人建立会话后才可推送。它不代表读取员工的原有私聊。
多企业部署可在各自组织安装/授权，仍不能推导出跨组织发送权限。

飞书文档

文档页支持普通文档和知识库链接，读取目录或全文，保留本地结构化快照。
需要文档只读权限，知识库解析可能另需权限；还必须拥有该文档的访问权。
表格、多维表格、文档内附件并不等于正文，后续分别接专用模块。

数据与代码

传输、聊天存储、文档读取、界面分别维护；不把聊天或凭证写进代码仓库。
数据按应用和成员隔离，保存在本机，不自动交给模型。
参考：open.feishu.cn（应用发布、可用范围、机器人对外共享文档）。
""")
    guide.configure(state="disabled")

    sender = FeishuSender(SendingCLI(executable, private_root()))
    send_name = tk.StringVar()
    ttk.Label(send_tab, text="以当前授权成员身份发送；请先查找并选择组织内联系人").pack(anchor="w", padx=12, pady=12)
    ttk.Entry(send_tab, textvariable=send_name).pack(fill="x", padx=12)
    send_choices = tk.Listbox(send_tab, height=5, exportselection=False)
    send_choices.pack(fill="x", padx=12, pady=8)
    contact_rows = []
    def got_contacts(rows):
        nonlocal contact_rows
        contact_rows = rows
        send_choices.delete(0, "end")
        for row in rows:
            send_choices.insert("end", row["name"])
        state.set(f"找到 {len(rows)} 位组织内联系人")
    def find_contacts():
        name = send_name.get()
        job(lambda: sender.contacts(name), got_contacts)
    ttk.Button(send_tab, text="查找联系人", command=find_contacts).pack(anchor="w", padx=12)
    send_text = tk.Text(send_tab, height=8, wrap="word")
    send_text.pack(fill="x", padx=12, pady=12)
    def send_message():
        selected = send_choices.curselection()
        if busy or not selected:
            return
        person = contact_rows[selected[0]]
        text = send_text.get("1.0", "end-1c")
        if not messagebox.askyesno("确认发送", "收件人：" + person["name"] + "\n\n" + text):
            return
        request = uuid.uuid4().hex
        job(lambda: sender.send(person["user_id"], text, request), lambda value: state.set("发送成功（平台已返回消息编号）"))
    ttk.Button(send_tab, text="发送消息", command=send_message).pack(anchor="w", padx=12)
    ttk.Label(send_tab, textvariable=state, wraplength=950).pack(fill="x", padx=12, pady=12)
    ttk.Label(send_tab, text="自动调用接口：http://127.0.0.1:8786；本地配置文件 sending-api.json 保存令牌。", wraplength=950).pack(fill="x", padx=12)

    def poll():
        nonlocal busy, watching
        try:
            while True:
                done, value, error = out.get_nowait()
                busy = False
                if error:
                    watching = False
                    state.set(error + "；持续读取已暂停")
                else:
                    done(value)
        except queue.Empty:
            pass
        root.after(150, poll)
    def tick():
        if watching and not busy:
            sync()
        root.after(60000, tick)
    poll()
    tick()
    root.after(300, lambda: job(reader.cli.account, logged))
    root.mainloop()


if __name__ == "__main__":
    main()
