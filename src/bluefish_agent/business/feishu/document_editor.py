"""Narrow plain-text block edits with revision checks, journal and readback."""

import hashlib
import json
import re
from ...feishu_reader import ReadError
from .document_intents import cloud_edit_intent, DOCUMENT_LINK

TEXT_TYPES = {
    2: "text",
    3: "heading1",
    4: "heading2",
    5: "heading3",
    6: "heading4",
    7: "heading5",
    8: "heading6",
    9: "heading7",
    10: "heading8",
    11: "heading9",
    12: "bullet",
    13: "ordered",
    15: "quote",
}


class EditingPermissionRequired(ReadError):
    pass


def text_of(block):
    field = TEXT_TYPES.get(block.get("block_type"))
    if not field:
        return None
    elements = block.get(field, {}).get("elements", [])
    if any(
        set(e) != {"text_run"}
        or any(
            v not in (False, None, "") for v in e["text_run"].get("text_element_style", {}).values()
        )
        for e in elements
    ):
        return None
    return "".join(e["text_run"].get("content", "") for e in elements)


class DocumentEditor:
    def __init__(self, inbox, api):
        self.inbox, self.api = inbox, api
        self.cli = api.cli
        with inbox.db() as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS document_edits(account TEXT,request TEXT,state TEXT,data TEXT,PRIMARY KEY(account,request))"
            )

    def get(self, path, params=None):
        args = ("api", "GET", path, "--as", "user", "--format", "json")
        if params:
            args += ("--params", json.dumps(params))
        return self.cli._execute(args).get("data", {})

    def read_blocks(self, url, data):
        if url not in json.dumps([data["goal"], data["steps"]], ensure_ascii=False):
            raise ReadError("目标链接没有本任务来源")
        _, doc = self.api.target(url)
        meta = self.get("/open-apis/docx/v1/documents/" + doc).get("document", {})
        if not isinstance(meta.get("revision_id"), int):
            raise ReadError("没有取得有效文档版本，拒绝编辑")
        page = self.get("/open-apis/docx/v1/documents/" + doc + "/blocks", {"page_size": 100})
        blocks = [
            {"block_id": b["block_id"], "text": text_of(b), "block_type": b.get("block_type")}
            for b in page.get("items", [])
            if b.get("block_id") != doc and text_of(b) is not None
        ]
        return {
            "url": url,
            "document_id": doc,
            "revision": meta.get("revision_id"),
            "blocks": blocks,
            "has_more": page.get("has_more", False),
            "scope": "仅纯文本块；富文本、表格、附件不直接覆盖",
        }

    def edit(self, account, task, data, action):
        if self.cli.account()[0] != account:
            raise ReadError("账号已变化，未写入")
        goal = data.get("original_goal", data["goal"])
        url = action.get("url", "")
        block = action.get("block_id", "")
        new = action.get("text")
        if not cloud_edit_intent(goal):
            raise ReadError("原任务没有云文档修改授权")
        links = re.findall(DOCUMENT_LINK, goal)
        if url not in links:
            raise ReadError("编辑需要在原始请求中明确目标链接")
        if len(set(links)) > 1 and not re.search(
            r"(?:在|到|往|目标(?:文档)?[：:]?)\s*" + re.escape(url), goal
        ):
            raise ReadError("多个链接时需明确哪个是编辑目标")
        if not isinstance(new, str) or not 1 <= len(new) <= 8000:
            raise ReadError("块文本须为1至8000字")
        snapshots = [
            s["result"]
            for s in data["steps"]
            if s.get("tool") == "read_blocks" and s.get("argument") == url
        ]
        if not snapshots:
            raise ReadError("先读取目标内容块")
        snapshot = snapshots[-1]
        old = next((b for b in snapshot["blocks"] if b["block_id"] == block), None)
        if old is None:
            raise ReadError("目标块不属于已读取的纯文本块")
        if old["block_type"] not in (2, 12, 13, 15):
            raise ReadError("只修改正文段落、列表或引用，不能覆盖标题")
        if re.search(r"加一句|添加一句|补充一句|追加", goal) and not new.startswith(old["text"]):
            raise ReadError("追加请求必须保留原块内容，不能替换原文")
        if block not in goal:
            editable = [b for b in snapshot["blocks"] if b["block_type"] in (2, 12, 13, 15)]
            if snapshot.get("has_more"):
                raise ReadError("内容块清单未完整读取，请明确目标块编号")
            if len(editable) > 1:
                selector = action.get("selector", "")
                matches = [
                    b for b in editable if isinstance(selector, str) and selector in b["text"]
                ]
                if (
                    not isinstance(selector, str)
                    or len(selector) < 2
                    or selector not in goal
                    or len(matches) != 1
                    or matches[0]["block_id"] != block
                ):
                    raise ReadError("多个正文块时需提供原请求中的唯一块内容定位词")
        sources = action.get("sources", [])
        if not isinstance(sources, list) or len(sources) > 5:
            raise ReadError("参考材料最多五份")
        for source in sources:
            if not isinstance(source, dict):
                raise ReadError("参考材料格式无效")
            if source.get("url") not in links:
                raise ReadError("首版编辑需要在原始请求中明确参考文档链接")
            evidence = next(
                (
                    s["result"].get("content", "")
                    for s in reversed(data["steps"])
                    if s.get("tool") == "read_doc" and s.get("argument") == source.get("url")
                ),
                None,
            )
            if (
                not evidence
                or not isinstance(source.get("quote"), str)
                or len(source["quote"]) < 8
                or source["quote"] not in evidence
            ):
                raise ReadError("参考文档必须先读取并提供正文证据")
        if re.search(r"根据|参考|依据", goal) and not sources:
            raise ReadError("缺少参考材料核对证据")
        if not self.api.can(url, "edit"):
            raise EditingPermissionRequired("目标文档没有编辑权限，未修改")
        identity = hashlib.sha256(
            json.dumps(
                [task, data.get("revision", 0), url, block, new], ensure_ascii=False
            ).encode()
        ).hexdigest()
        with self.inbox.db() as db:
            prior = db.execute(
                "SELECT state,data FROM document_edits WHERE account=? AND request=?",
                (account, identity),
            ).fetchone()
        if prior:
            if prior[0] == "verified":
                return json.loads(prior[1])
            raise ReadError("该编辑已尝试但结果未确认，不能自动重复写入")
        _, doc = self.api.target(url)
        current = self.get("/open-apis/docx/v1/documents/" + doc + "/blocks/" + block).get(
            "block", {}
        )
        revision = (
            self.get("/open-apis/docx/v1/documents/" + doc).get("document", {}).get("revision_id")
        )
        if text_of(current) != old["text"] or revision != snapshot["revision"]:
            raise ReadError("文档已被他人修改，请重新读取后再编辑")
        if self.cli.account()[0] != account:
            raise ReadError("写入前账号已变化，未修改文档")
        record = {
            "url": url,
            "block_id": block,
            "before": old["text"],
            "after": new,
            "sources": sources,
            "revision": revision,
        }
        with self.inbox.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='agent_plans'").fetchone():
                current_plan = db.execute(
                    "SELECT state,data FROM agent_plans WHERE account=? AND task=?", (account, task)
                ).fetchone()
                if current_plan and (
                    current_plan[0] == "cancelled"
                    or json.loads(current_plan[1]).get("revision", 0) != data.get("revision", 0)
                ):
                    raise ReadError("任务已取消或要求已更新，未写入")
            db.execute(
                "INSERT INTO document_edits VALUES(?,?,?,?)",
                (account, identity, "pending", json.dumps(record, ensure_ascii=False)),
            )
        try:
            self.cli._execute(
                (
                    "api",
                    "PATCH",
                    "/open-apis/docx/v1/documents/" + doc + "/blocks/" + block,
                    "--as",
                    "user",
                    "--params",
                    json.dumps({"document_revision_id": revision}),
                    "--data",
                    json.dumps(
                        {"update_text_elements": {"elements": [{"text_run": {"content": new}}]}},
                        ensure_ascii=False,
                    ),
                    "--format",
                    "json",
                )
            )
            actual = self.get("/open-apis/docx/v1/documents/" + doc + "/blocks/" + block).get(
                "block", {}
            )
            if text_of(actual) != new:
                raise ReadError("写入回读不一致，需人工核对")
        except Exception:
            with self.inbox.db() as db:
                db.execute(
                    "UPDATE document_edits SET state='unknown' WHERE account=? AND request=?",
                    (account, identity),
                )
            raise
        with self.inbox.db() as db:
            db.execute(
                "UPDATE document_edits SET state='verified' WHERE account=? AND request=?",
                (account, identity),
            )
        return record
