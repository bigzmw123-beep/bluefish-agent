"""Retrieve small source-local passages, then verify exact quotes and positions."""

import re

from ...agent_core.loop import Node, Revise
from ..files import document_text


def nodes(questions, sources):
    if sorted(q["source"] for q in questions) != sorted(sources):
        raise Revise("每份原始文档须指定一个查找问题")
    work = [Node(q["source"], "extractor", q) for q in sorted(questions, key=lambda q: q["source"])]
    return [*work, Node("collect", "reduce", {}, tuple(n.key for n in work))]


def passages(text, question):
    """Rank overlapping windows without putting a whole corpus into model history."""
    if len(text) <= 3200:
        return [text]
    terms = {
        m.group(1) or m.group()
        for m in re.finditer(r"[a-z0-9_-]{2,}|(?=([\u4e00-\u9fff]{2}))", question.lower())
    }
    windows = []
    for start in range(0, len(text), 660):
        part = text[start : start + 800].lower()
        windows.append((sum(term in part for term in terms), start))
    hits = sorted(start for _, start in sorted(windows, key=lambda p: (-p[0], p[1]))[:4])
    return [text[start : start + 800] for start in hits]


def evidence(text, segments, quotes):
    if not quotes:
        raise Revise("暂未定位到原文依据，请调整检索问题或请用户补充原文")
    items = []
    for quote in quotes:
        pos = text.find(quote)
        if not quote.strip() or pos < 0 or not any(quote in s for s in segments):
            raise Revise("引文与原文不一致，必须逐字引用连续原文")
        items.append({"quote": quote, "offset": pos, "line": 1 + text.count("\n", 0, pos)})
    return {"items": items, "sampled": len(text) > 3200}


def collect(sources, inputs):
    return {"sources": [dict(name=sources[key]["name"], **inputs[key]) for key in sorted(inputs)]}


def verify(ctx, sources, questions, results):
    verified = {}
    for q in questions:
        key = q["source"]
        text = document_text(ctx, sources[key]["name"])
        quotes = [e["quote"] for e in results[key]["items"]]
        record = evidence(text, passages(text, q["question"]), quotes)
        if record != results[key]:
            raise Revise("引文位置与原文不一致")
        verified[key] = record
    if results["collect"] != collect(sources, verified):
        raise Revise("摘录汇总与原始引文不一致")
    return results["collect"]
