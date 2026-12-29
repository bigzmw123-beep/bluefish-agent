"""Keep product terms, remove generic document wording in bounded query variants."""

import html
import re
from urllib.parse import urlsplit


def document_queries(query):
    original = query.strip()[:100]
    core = re.sub(
        r"(?i)产品需求文档|需求文档|说明文档|使用手册|接口文档|文档|文件|资料|链接|PRD",
        " ",
        original,
    )
    core = re.sub(r"\s+", " ", core).strip()
    return list(dict.fromkeys(q for q in (original, core) if len(q) >= 2))[:2]


def plain_title(value):
    return html.unescape(re.sub(r"<[^>]+>", "", str(value))).strip()


def content_title(content):
    match = re.search(r"<title\b[^>]*>(.*?)</title>", content, re.I | re.S) or re.search(
        r"^\s*#\s+(.+)", content, re.M
    )
    return plain_title(match[1]) if match else ""


def candidate_owners(data):
    """Only the owner of the actual insufficient candidate, not arbitrary search hits."""
    candidate = data.get("unverified_candidate", {}).get("url")
    if not candidate:
        return []
    path = urlsplit(candidate).path.rstrip("/")
    target = data.get("material_need", {}).get("description") or data["goal"]
    normalize = lambda value: re.sub(r"\s+", "", value).casefold()
    owners = {}
    for step in data["steps"]:
        if step.get("tool") not in ("search_docs", "search_local"):
            continue
        found = (
            step.get("result", {}).get("results", [])
            if step["tool"] == "search_docs"
            else step.get("result", {}).get("matches", [])
        )
        for result in found:
            meta = result.get("result_meta", {})
            url = meta.get("url", "")
            if not isinstance(url, str) or urlsplit(url).path.rstrip("/") != path:
                continue
            title = plain_title(result.get("title") or result.get("title_highlighted", ""))
            if not title or normalize(title) not in normalize(target):
                continue
            uid, name = meta.get("owner_id"), meta.get("owner_name")
            if (
                isinstance(uid, str)
                and re.fullmatch(r"ou_[A-Za-z0-9_-]+", uid)
                and isinstance(name, str)
                and 1 <= len(name) <= 50
            ):
                owners[uid] = {"user_id": uid, "name": name, "url": candidate}
    return list(owners.values())


def search_documents(cli, query):
    results = {}
    attempts = []
    unsupported = 0
    more = False
    for term in document_queries(query):
        attempts.append(term)
        response = cli.call(
            "docs",
            "+search",
            "--as",
            "user",
            "--query",
            term,
            "--page-size",
            "10",
            "--format",
            "json",
        ).get("data", {})
        more = more or bool(response.get("has_more"))
        for item in response.get("results", []):
            meta = item.get("result_meta", {})
            url = meta.get("url")
            if not isinstance(url, str):
                continue
            if meta.get("doc_types") not in (None, "DOCX", "DOC") or not re.search(
                r"/(docx|wiki)/", url
            ):
                unsupported += 1
                continue
            results[url] = {
                "entity_type": item.get("entity_type"),
                "title": plain_title(item.get("title_highlighted", "")),
                "title_highlighted": item.get("title_highlighted", ""),
                "summary_highlighted": (item.get("summary_highlighted") or "")[:800],
                "result_meta": {
                    k: meta[k]
                    for k in (
                        "url",
                        "owner_id",
                        "owner_name",
                        "token",
                        "doc_types",
                        "update_time",
                        "is_cross_tenant",
                    )
                    if k in meta
                },
            }
    core = document_queries(query)[-1] if attempts else query
    normalize = lambda value: re.sub(r"\s+", "", value).casefold()
    ranked = sorted(
        results.values(),
        key=lambda r: (
            normalize(r["title"]) != normalize(core),
            normalize(core) not in normalize(r["title"]),
        ),
    )
    return {
        "results": ranked[:10],
        "queries_tried": attempts,
        "has_more": more or len(ranked) > 10,
        "candidate_count": len(ranked),
        "unsupported_count": unsupported,
        "scope": "本人已授权可见资料；不限定作者为本人；结果未覆盖全部分页",
    }
