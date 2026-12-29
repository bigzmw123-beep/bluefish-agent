"""Feishu tools, owner-maintained knowledge and explicit sharing policy."""

import json
import re
from ...feishu_documents import FeishuDocuments
from ...feishu_reader import ReadError
from .app_discovery import AppDiscovery
from .people_cards import PeopleCards
from ...agent_core.model import json_decision
from ...teleagent_inbox import message_time
from .resource_api import ResourceAPI
from .materials import MaterialService
from .permissions import PermissionService
from .document_search import search_documents, content_title, candidate_owners
from .document_editor import DocumentEditor
from .permission_recipient import PermissionRecipient


URL_PATTERN = r'https://[^\s<>"\\]+/(?:docx|wiki)/[A-Za-z0-9_-]+'


class PersonalTools:
    def __init__(self, inbox):
        self.inbox = inbox
        self.cli = inbox.reader.cli
        self.documents = FeishuDocuments(self.cli, inbox.reader.root)
        self.policy_path = inbox.reader.root / "personal-policy.json"
        self.applications = AppDiscovery(self.cli, inbox.sender)
        self.cards = PeopleCards(inbox.reader)
        self.resources = ResourceAPI(self.cli)
        self.materials = MaterialService(inbox, self.resources)
        self.permissions = PermissionService(inbox, self.resources, self)
        self.editor = DocumentEditor(inbox, self.resources)
        self.permission_recipient = PermissionRecipient(self)
        self.materials.bootstrap_snapshots(self.documents)

    def policy(self):
        if not self.policy_path.exists():
            return {"responsibilities": {}, "share_grants": {}}
        return json.loads(self.policy_path.read_text(encoding="utf-8"))

    def owner_id(self):
        value = self.cli.call("auth", "status", "--json")
        return value.get("data", value).get("identities", {}).get("user", {}).get("openId")

    def search_local(self, query, data):
        account, _ = self.cli.account()
        matches = self.materials.search(account, query)
        diagnostic = {}
        if not matches:
            try:
                diagnostic["catalog_pages_refreshed"] = self.materials.refresh()
            except ReadError as exc:
                diagnostic["catalog_error"] = str(exc)
            matches = self.materials.search(account, query)
        if self.cli.account()[0] != account:
            raise ReadError("账号已变化，停止返回原账号资料")
        return {
            "matches": matches,
            "responsibility_facts": self.policy().get("responsibilities", {}),
            **diagnostic,
        }

    def search_docs(self, query, data):
        account, _ = self.cli.account()
        result = search_documents(self.cli, query)
        if self.cli.account()[0] != account:
            raise ReadError("账号已变化，停止返回原账号检索结果")
        for candidate in result["results"]:
            self.materials.index(
                account,
                candidate["result_meta"]["url"],
                candidate["title"],
                candidate["summary_highlighted"],
                candidate["result_meta"],
            )
        return result

    def search_messages(self, query, data):
        args = [
            "im",
            "+messages-search",
            "--as",
            "user",
            "--query",
            query[:100],
            "--page-size",
            "10",
            "--no-reactions",
            "--format",
            "json",
        ]
        # Colleague requests cannot pull unrelated private chats into their task.
        if data["requester"] != self.owner_id() or data["requester"].startswith("group:"):
            args += ["--chat-id", data["chat"]]
        return self.cli.call(*args).get("data", {})

    def read_doc(self, url, data):
        evidence = json.dumps([data["goal"], data["steps"]], ensure_ascii=False)
        if url not in re.findall(URL_PATTERN, evidence):
            raise ReadError("文档链接没有检索或消息来源，不能猜测链接")
        result = self.documents.fetch(url)
        account, _ = self.cli.account()
        self.materials.index(account, url, content_title(result["content"]), result["content"])
        return {"url": url, "content": result["content"][:16000], "snapshot": result["path"]}

    def group_announcement(self, query, data):
        return self.inbox.groups.announcement(data["requester"])

    def group_files(self, query, data):
        return self.inbox.groups.files(data["requester"])

    def group_file_input(self, message_id, data):
        return self.inbox.groups.prepare_file(message_id, data, self.task_core)

    def search_cards(self, query, data):
        return self.cards.search(query)

    def read_blocks(self, url, data):
        return self.editor.read_blocks(url, data)

    def read_card(self, card_ref, data):
        refs = [
            c["ref"]
            for step in data["steps"]
            if step.get("tool") == "search_cards"
            for c in step.get("result", {}).get("cards", [])
        ]
        if card_ref not in refs:
            raise ReadError("名片编号没有本任务的搜索来源")
        return self.cards.read(card_ref)

    def search_apps(self, query, data):
        return self.applications.search(query)

    def resolve_owner(self, app_ref, data):
        return self.applications.resolve(app_ref, data["steps"])

    def resolve_inquiry(self, name, data):
        resolved = [
            s["result"]
            for s in data["steps"]
            if s.get("tool") == "read_card"
            and s.get("result", {}).get("person", {}).get("name") == name
        ]
        cards = self.name_cards(name, data)
        if len(cards) > 1:
            clarification = " ".join(
                s.get("text", "") for s in data["steps"] if s.get("from_requester")
            )
            selected = [
                ref
                for ref, c in cards.items()
                if c.get("department") and c["department"] in clarification
            ]
            resolved = (
                [r for r in resolved if r.get("ref") in selected] if len(selected) == 1 else []
            )
            if not resolved:
                raise ReadError("同名联系人尚未唯一确认，需澄清部门并读取对应名片")
        if not resolved:
            return self.resolve_person(name)
        person = resolved[-1]["person"]
        users = (
            self.cli.call(
                "contact",
                "+search-user",
                "--user-ids",
                person["user_id"],
                "--as",
                "user",
                "--format",
                "json",
            )
            .get("data", {})
            .get("users", [])
        )
        users = [
            u
            for u in users
            if u.get("open_id") == person["user_id"] and u.get("is_cross_tenant") is False
        ]
        if len(users) != 1:
            raise ReadError("负责人身份已变化，请澄清")
        return person["user_id"], users[0].get("p2p_chat_id", "")

    def name_cards(self, name, data):
        return {
            c["ref"]: c
            for s in data["steps"]
            if s.get("tool") == "search_cards"
            for c in s.get("result", {}).get("cards", [])
            if c.get("name") == name
        }

    def name_ambiguous(self, name, data):
        cards = self.name_cards(name, data)
        if len(cards) <= 1:
            return False
        clarification = " ".join(
            s.get("text", "") for s in data["steps"] if s.get("from_requester")
        )
        return (
            len(
                [
                    c
                    for c in cards.values()
                    if c.get("department") and c["department"] in clarification
                ]
            )
            != 1
        )

    def responsible_allowed(self, name, data):
        if not name:
            return False
        goal = (
            data["goal"]
            + " "
            + " ".join(s.get("text", "") for s in data["steps"] if s.get("from_requester"))
        )
        if re.search(r"(?:不要|别|禁止)\s*(?:向|问|找|联系|询问)\s*" + re.escape(name), goal):
            return False
        if self.name_ambiguous(name, data):
            return False
        normalize = lambda text: re.sub(r"\s+", "", str(text)).casefold()
        queries = [
            s["argument"]
            for s in data["steps"]
            if s.get("tool") == "search_cards"
            and s.get("argument")
            and normalize(s["argument"]) in normalize(data["goal"])
        ]
        for step in reversed(data["steps"]):
            result = step.get("result", {})
            if (
                step.get("tool") == "read_card"
                and result.get("source") == "visible_person_card"
                and result.get("person", {}).get("name") == name
            ):
                if any(
                    owner["user_id"] == result.get("person", {}).get("user_id")
                    for owner in candidate_owners(data)
                ):
                    return True
                signature = result.get("signature", "")
                if not re.search(
                    r"不负责|不要找我|别找我|不归我|不由我|负责人不是我|不再", signature
                ):
                    if any(normalize(q) in normalize(signature) for q in queries) and re.search(
                        r"负责|维护|对接|找我|咨询|产品顾问", signature
                    ):
                        return True
                break
        facts = self.policy().get("responsibilities", {})
        if any(key in data["goal"] and value == name for key, value in facts.items()):
            return True
        pattern = r"(?:指定负责人[：: ]+|向|问|找|联系)\s*" + re.escape(name)
        for match in re.finditer(pattern, goal):
            if not re.search(r"不要|别|禁止", goal[max(0, match.start() - 6) : match.start()]):
                return True
        return False

    def resolve_person(self, name):
        matches = [p for p in self.inbox.sender.contacts(name) if p["name"] == name]
        if len(matches) != 1:
            raise ReadError("负责人不唯一，请澄清")
        peer = matches[0]["user_id"]
        data = self.cli.call(
            "contact", "+search-user", "--user-ids", peer, "--as", "user", "--format", "json"
        ).get("data", {})
        users = [
            p
            for p in data.get("users", [])
            if p.get("open_id") == peer
            and p.get("is_cross_tenant") is False
            and p.get("p2p_chat_id")
        ]
        if len(users) != 1:
            raise ReadError("负责人需为已有私聊的同组织成员")
        return peer, users[0]["p2p_chat_id"]

    def share_allowed(self, peer, urls):
        if peer == self.owner_id():
            return True
        grants = self.policy().get("share_grants", {})
        return all(peer in grants.get(url, []) for url in urls)

    def approve_from_owner(self, account, sub, messages, coordinator):
        if sub["peer"] != self.owner_id():
            return
        for message in messages:
            sender = message.get("sender", {})
            if sender.get("id", sender.get("open_id")) != sub["peer"]:
                continue
            text = message.get("content", "")
            if not isinstance(text, str):
                continue
            match = re.fullmatch(r"允许分享\s*\[任务:([a-f0-9]{8})\]", text.strip())
            if not match:
                continue
            with self.inbox.db() as db:
                rows = db.execute(
                    "SELECT * FROM agent_plans WHERE account=? AND state='needs_sharing' AND substr(task,1,8)=?",
                    (account, match[1]),
                ).fetchall()
            if len(rows) != 1:
                continue
            plan = rows[0]
            data = json.loads(plan["data"])
            if message_time(message.get("create_time")) < data["created"]:
                continue
            policy = self.policy()
            grants = policy.setdefault("share_grants", {})
            for url in data.get("pending_share", []):
                allowed = grants.setdefault(url, [])
                if data["requester"] not in allowed:
                    allowed.append(data["requester"])
            tmp = self.policy_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(policy, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.policy_path)
            data["share_approval_message"] = message.get("message_id")
            coordinator.save(account, plan["task"], "resuming", data)


def make_decider(provider, model, tools, metrics=None):
    from .specialist_planner import SpecialistPlanner

    return SpecialistPlanner(
        lambda prompt, packet, allowed: json_decision(provider, model, prompt, packet, allowed),
        tools,
        metrics=metrics,
    )
