"""Detect absent body without treating a matching title as verified document content."""

import re


def body_quality(content):
    if not isinstance(content, str) or not content.strip():
        return "empty"
    text = re.sub(r"<title\b[^>]*>.*?</title>", "", content, flags=re.I | re.S)
    lines = [
        line
        for line in text.splitlines()
        if not re.match(r"^\s*#{1,6}\s", line) and not re.fullmatch(r"\s*[-=*_]{3,}\s*", line)
    ]
    body = re.sub(r"<[^>]+>", "", "\n".join(lines)).strip()
    if not body:
        return "title_only"
    return "body" if len(re.sub(r"\s+", "", body)) >= 8 else "thin"


def locator_goal(goal):
    return bool(re.search(r"找|查找|链接|给我|发给我|发我", goal)) and not re.search(
        r"编写|实现|代码|客户端|接口调用|运行测试|执行测试|测试接口|根据.*(?:写|生成|整理)", goal
    )
