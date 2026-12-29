"""MCP stdio entry for TeleAgent's personal Feishu inbox."""
import json
import os
from pathlib import Path
import sys

from .feishu_reader import FeishuReader, LarkCLI, ReadError, private_root
from .feishu_sender import FeishuSender, SendingCLI
from .teleagent_inbox import PersonalInbox


TOOLS = [
    {"name":"subscribe_colleague","description":"订阅一个姓名唯一的组织内同事。仅接收订阅后的 /任务 消息；需本人明确指定同事。",
     "inputSchema":{"type":"object","properties":{"name":{"type":"string"}},"required":["name"],"additionalProperties":False}},
    {"name":"receive_tasks","description":"同步订阅同事的个人私聊，列出待领取任务。不执行任务，不自动回复。空列表不代表有后台监听。",
     "inputSchema":{"type":"object","properties":{},"additionalProperties":False}},
    {"name":"claim_task","description":"领取指定任务，返回任务内容和领取凭证。只有领取成功后才能执行。",
     "inputSchema":{"type":"object","properties":{"task_id":{"type":"string"}},"required":["task_id"],"additionalProperties":False}},
    {"name":"reply_task","description":"将最终结果回复给原任务发起人。收件人不能由模型指定。发送会对其他人可见。",
     "inputSchema":{"type":"object","properties":{"task_id":{"type":"string"},"claim_token":{"type":"string"},"result":{"type":"string"}},"required":["task_id","claim_token","result"],"additionalProperties":False}}
]


def dispatch(inbox, method, params):
    if method == "initialize":
        return {"protocolVersion":"2024-11-05","capabilities":{"tools":{}},"serverInfo":{"name":"personal-feishu-inbox","version":"0.1.0"}}
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools":TOOLS}
    if method != "tools/call":
        raise ReadError("不支持的方法")
    args = params.get("arguments",{})
    functions = {"subscribe_colleague":inbox.subscribe,"receive_tasks":inbox.poll,
                 "claim_task":inbox.claim,"reply_task":inbox.complete}
    name = params.get("name")
    if name not in functions:
        raise ReadError("未知工具")
    value = functions[name](**args)
    return {"content":[{"type":"text","text":json.dumps(value,ensure_ascii=False)}]}


def main():
    root = private_root()
    executable = Path(os.environ.get("BLUEFISH_LARK_CLI","D:/QQ-AI/tools/feishu-cli/node_modules/@larksuite/cli/bin/lark-cli.exe"))
    inbox = PersonalInbox(FeishuReader(LarkCLI(executable,root),root),FeishuSender(SendingCLI(executable,root)))
    for raw in sys.stdin.buffer:
        request = None
        try:
            request = json.loads(raw.decode("utf-8"))
            if "id" not in request:
                continue
            result = dispatch(inbox,request.get("method"),request.get("params",{}))
            response = {"jsonrpc":"2.0","id":request["id"],"result":result}
        except Exception as exc:
            text = str(exc) if isinstance(exc,ReadError) else "本地处理失败；请核对状态，勿自动重试执行任务"
            if isinstance(request,dict) and request.get("method") == "tools/call":
                response = {"jsonrpc":"2.0","id":request.get("id"),"result":{"isError":True,"content":[{"type":"text","text":text}]}}
            else:
                response = {"jsonrpc":"2.0","id":request.get("id") if isinstance(request,dict) else None,"error":{"code":-32600,"message":text}}
        sys.stdout.buffer.write((json.dumps(response,ensure_ascii=False)+"\n").encode("utf-8"))
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
