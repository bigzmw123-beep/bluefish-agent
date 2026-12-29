"""Verify an inquiry recipient, send once, then persist a nonblocking wait."""

import time
from ...feishu_reader import ReadError
from .replies import inquiry


class ColleagueInquiry:
    def __init__(self, inbox, tools, save, clarify, defer_responsibility):
        self.inbox, self.tools, self.save = inbox, tools, save
        self.clarify, self.defer_responsibility = clarify, defer_responsibility

    def execute(self, account, task, data, action):
        name = str(action.get("name", ""))
        # First release only trusts owner-maintained responsibility facts or
        # an explicit name in the original goal, never a model-invented name.
        if not self.tools.responsible_allowed(name, data):
            if self.defer_responsibility(account, task, data, "unverified_person"):
                return True
            question = (
                "有同名联系人，你指哪个部门？"
                if hasattr(self.tools, "name_ambiguous") and self.tools.name_ambiguous(name, data)
                else "这份资料该找谁？"
            )
            self.clarify(account, task, data, question)
            return True
        peer, chat = (
            self.tools.resolve_inquiry(name, data)
            if hasattr(self.tools, "resolve_inquiry")
            else self.tools.resolve_person(name)
        )
        need = data.get("material_need")
        inquiry_goal = (
            need["description"] + "，需包含" + "、".join(need["must_include"])
            if need
            else data["goal"]
        )
        text = inquiry(inquiry_goal, task, bool(data["checked"]))
        if data.get("wait", {}).get("step") != data["step"]:
            data["wait"] = {
                "peer": peer,
                "chat": chat,
                "since": time.time(),
                "name": name,
                "step": data["step"],
            }
        if not self.save(account, task, "acting", data):
            return False
        # Stable IDs make a crash after send recoverable through sender journal.
        receipt = self.inbox.sender.send(
            peer,
            text,
            "ask-" + task + "-r" + str(data.get("revision", 0)) + "-" + str(data["step"]),
        )
        data["wait"]["message_id"] = receipt.get("message_id")
        data["wait"]["chat"] = receipt.get("chat_id") or chat
        if not data["wait"]["chat"]:
            raise ReadError("询问已发送，但没有会话回执，需核对后续办")
        data.pop("pending", None)
        data["step"] += 1
        self.save(account, task, "waiting", data)
        self.inbox.sender.send(
            data["requester"],
            "已询问" + name + "，等回复。",
            "wait-" + task + "-r" + str(data.get("revision", 0)) + "-" + str(data["step"]),
        )
        return True
