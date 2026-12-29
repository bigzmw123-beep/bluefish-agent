"""Bounded responsibility discovery before giving up, without inventing contacts."""

import re
from .document_search import candidate_owners
from .settings import DEFAULT_LIMITS


def queries(data, tools, limit=DEFAULT_LIMITS.discovery_queries):
    goal = data.get("material_need", {}).get("description") or data.get(
        "original_goal", data["goal"]
    )
    first = re.split(r"[，,。；;\n]", goal, maxsplit=1)[0]
    first = re.sub(r"^(?:请|帮我|帮忙|麻烦|给我|把|找一下|查一下|找|查找|寻找)+", "", first)
    first = re.sub(
        r"(?i)产品需求文档|说明文档|使用手册|接口说明|文档|文件|资料|链接|PRD|发给我|给我|发我|最新版|最新|再找找",
        "",
        first,
    ).strip(" ：:。")
    broad = re.sub(r"(?i)(?:智能体|MCP|需求|说明|负责人)+$", "", first).strip()
    normalize = lambda text: re.sub(r"\s+", "", str(text)).casefold()
    earlier = [
        s.get("argument", "")
        for s in data["steps"]
        if s.get("tool") in ("search_local", "search_docs", "search_messages")
    ]
    seeds = [q for q in earlier if q and normalize(q) in normalize(goal)]
    owners = candidate_owners(data)
    if callable(getattr(tools, "owner_id", None)):
        owners = [owner for owner in owners if owner["user_id"] != tools.owner_id()]
    values = [*(owner["name"] for owner in owners), *seeds, first, broad]
    # Explicitly named people and owner-maintained responsibility facts may have
    # empty bios; still require resolving a real current card before contact.
    values += re.findall(r"(?:向|联系|询问|问)\s*([\u4e00-\u9fff]{2,5})(?=[，,。；;\s]|$)", goal)
    if callable(getattr(tools, "policy", None)):
        values += [
            name
            for key, name in tools.policy().get("responsibilities", {}).items()
            if key in goal and isinstance(name, str)
        ]
    output = []
    seen = set()
    for value in values:
        key = normalize(value)
        if (
            2 <= len(value) <= 50
            and key not in seen
            and key not in ("资料", "文档", "文件", "产品", "负责人", "prd", "mcp")
        ):
            output.append(value)
            seen.add(key)
    return output[:limit]


class ResponsibilityDiscovery:
    def __init__(self, tools, limits=DEFAULT_LIMITS):
        self.tools, self.limits = tools, limits

    def start(self, data, reason):
        if re.search(
            r"(?:不要|别|禁止|无需|不用)(?:再)?(?:问人|找人|联系同事|联系任何人|找负责人)",
            data["goal"],
        ):
            return False
        if not all(
            callable(getattr(self.tools, name, None))
            for name in ("search_cards", "read_card", "responsible_allowed")
        ):
            return False
        if not any(
            s.get("tool") in ("search_local", "search_docs", "search_messages")
            for s in data["steps"]
        ):
            return False
        previous = data.get("responsibility_discovery", {})
        if previous.get("revision") == data.get("revision", 0):
            return False
        terms = queries(data, self.tools, self.limits.discovery_queries)
        if not terms:
            return False
        data["responsibility_discovery"] = {
            "active": True,
            "revision": data.get("revision", 0),
            "start": len(data["steps"]),
            "queries": terms[: self.limits.discovery_queries],
            "actions": 0,
            "reason": reason,
        }
        return True

    def next(self, data):
        state = data["responsibility_discovery"]
        steps = data["steps"][state["start"] :]
        if state["actions"] >= self.limits.discovery_actions:
            state.update(active=False, outcome="budget_exhausted")
            return None
        searches = [s for s in steps if s.get("tool") == "search_cards"]
        read = [s for s in steps if s.get("tool") == "read_card"]
        refs = {s.get("argument") for s in read}
        cards = {
            c.get("ref"): c
            for s in searches
            for c in s.get("result", {}).get("cards", [])
            if c.get("ref")
        }
        action = None
        unread = [ref for ref in cards if ref not in refs]
        if unread and len(refs) < self.limits.discovery_cards:
            action = {"action": "read_card", "card_ref": unread[0]}
        else:
            names = list(
                dict.fromkeys(
                    s.get("result", {}).get("person", {}).get("name")
                    for s in read
                    if s.get("result", {}).get("source") == "visible_person_card"
                    and self.tools.responsible_allowed(
                        s.get("result", {}).get("person", {}).get("name"), data
                    )
                )
            )
            incomplete = bool(unread) or any(
                s.get("result", {}).get("has_more_matches")
                or s.get("result", {}).get("remote_name_search_incomplete")
                for s in searches
            )
            if len(names) == 1 and not incomplete:
                state.update(active=False, outcome="responsible_verified", name=names[0])
                action = {"action": "ask", "name": names[0]}
            elif len(names) > 1 or incomplete:
                state.update(active=False, outcome="ambiguous")
                return None
            else:
                queried = {s.get("argument") for s in searches}
                remaining = [q for q in state["queries"] if q not in queried]
                if remaining:
                    action = {"action": "search_cards", "query": remaining[0]}
                else:
                    state.update(active=False, outcome="no_verified_responsible")
                    return None
        state["actions"] += 1
        return action

    def question(self, data):
        state = data.get("responsibility_discovery", {})
        if state.get("outcome") == "ambiguous":
            return "可见名片有多个候选，暂时无法唯一确认负责人。能指定姓名或部门吗？"
        return "已查找资料和可见同事名片，仍未确认负责人。能提供负责人的姓名或部门吗？"
