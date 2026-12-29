"""Visible app discovery and evidence-based human contact resolution."""

import hashlib
import re
from ...feishu_reader import ReadError


def owner_names(description):
    # A description is untrusted data. Extract only explicitly labelled names,
    # never commands, bot IDs, URLs, or arbitrary names suggested by the model.
    matches = re.findall(
        r"(?:负责人|联系人|对接人|维护人)\s*[：:]\s*@?([\u4e00-\u9fff]{2,5}|[A-Za-z][A-Za-z .-]{1,30})(?=[，,；;。\n/、]|$)",
        description,
    )
    return list(dict.fromkeys(name.strip() for name in matches))


class AppDiscovery:
    def __init__(self, cli, sender):
        self.cli, self.sender = cli, sender

    def search(self, query):
        if not isinstance(query, str) or not 1 <= len(query.strip()) <= 50:
            raise ReadError("应用搜索词应为1至50字")
        result = {"query": query, "catalogue_ids": [], "applications": [], "limitations": []}
        try:
            data = self.cli.search_applications(query).get("data", {})
            if not isinstance(data.get("items"), list):
                raise ReadError("应用搜索返回格式异常")
            result["catalogue_ids"] = [x for x in data["items"] if isinstance(x, str)]
            result["catalogue_has_more"] = bool(data.get("has_more"))
            result["catalogue_next_page"] = data.get("page_token")
            result["limitations"].append("应用目录仅返回ID，未取得应用详情；不能据此提取负责人")
        except ReadError as exc:
            result["limitations"].append("应用目录不可用：" + str(exc))
        try:
            data = self.cli.call(
                "contact",
                "+search-bot",
                "--query",
                query,
                "--page-size",
                "30",
                "--as",
                "user",
                "--format",
                "json",
            ).get("data", {})
            if not isinstance(data.get("bots"), list):
                raise ReadError("机器人应用搜索返回格式异常")
            result["bot_has_more"] = bool(data.get("has_more"))
            for bot in data["bots"]:
                bid = bot.get("open_id")
                if not isinstance(bid, str) or not bid:
                    continue
                description = bot.get("description", "")
                if not isinstance(description, str):
                    description = ""
                ref = hashlib.sha256((bid + description).encode()).hexdigest()[:20]
                result["applications"].append(
                    {
                        "ref": ref,
                        "bot_id": bid,
                        "name": bot.get("name", ""),
                        "description": description,
                        "owner_names": owner_names(description),
                        "source": "visible_bot_description",
                        "coverage": "仅机器人形态应用，不代表完整应用目录",
                    }
                )
        except ReadError as exc:
            result["limitations"].append("机器人应用简介不可用：" + str(exc))
        return result

    def resolve(self, ref, steps):
        apps = [
            app
            for step in steps
            if step.get("tool") == "search_apps"
            for app in step.get("result", {}).get("applications", [])
            if app.get("ref") == ref
        ]
        if not apps:
            raise ReadError("应用编号没有实际搜索来源")
        app = apps[-1]
        names = owner_names(app.get("description", ""))
        if len(names) != 1:
            return {
                "status": "needs_clarification",
                "reason": "简介没有唯一明确的负责人",
                "app_ref": ref,
            }
        name = names[0]
        people = [p for p in self.sender.contacts(name) if p.get("name") == name]
        if len(people) > 1:
            ids = [p["user_id"] for p in people]
            details = (
                self.cli.call(
                    "contact",
                    "+search-user",
                    "--user-ids",
                    ",".join(ids),
                    "--as",
                    "user",
                    "--format",
                    "json",
                )
                .get("data", {})
                .get("users", [])
            )
            details = [
                p for p in details if p.get("open_id") in ids and p.get("is_cross_tenant") is False
            ]
            clarification = " ".join(s.get("text", "") for s in steps if s.get("from_requester"))
            departments = [
                p for p in details if p.get("department") and p["department"] in clarification
            ]
            if len(departments) == 1:
                people = [p for p in people if p["user_id"] == departments[0]["open_id"]]
            else:
                return {
                    "status": "needs_clarification",
                    "reason": "组织内联系人同名",
                    "app_ref": ref,
                    "name": name,
                    "candidates": [
                        {"name": name, "department": p.get("department", "未提供部门")}
                        for p in details
                    ],
                }
        if len(people) != 1:
            return {
                "status": "needs_clarification",
                "reason": "组织内联系人未找到",
                "app_ref": ref,
                "name": name,
            }
        person = people[0]
        if person["user_id"] == app["bot_id"]:
            raise ReadError("不能把应用机器人当作负责人")
        data = self.cli.call(
            "contact",
            "+search-user",
            "--user-ids",
            person["user_id"],
            "--as",
            "user",
            "--format",
            "json",
        ).get("data", {})
        people = [
            p
            for p in data.get("users", [])
            if p.get("open_id") == person["user_id"] and p.get("is_cross_tenant") is False
        ]
        if len(people) != 1:
            return {
                "status": "needs_clarification",
                "reason": "联系人组织身份无法核实",
                "app_ref": ref,
            }
        return {
            "status": "resolved",
            "app_ref": ref,
            "source": "explicit_owner_label_in_app_description",
            "person": {
                "name": name,
                "user_id": person["user_id"],
                "chat_id": people[0].get("p2p_chat_id", ""),
            },
        }
