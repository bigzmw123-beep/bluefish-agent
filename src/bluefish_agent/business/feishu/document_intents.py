"""Explicit new document requests must not be consumed as waiting-task material."""

import re

DOCUMENT_LINK = r"https://[A-Za-z0-9.-]+/(?:docx|wiki)/[A-Za-z0-9_-]+"


def explicit_link_task(text):
    return bool(
        re.search(DOCUMENT_LINK, text)
        and re.search(
            r"总结|概括|归纳|摘要|能读|读取|能看|补充|添加|加一句|追加|修改|填充|写入|插入", text
        )
    )


def cloud_edit_intent(text):
    edit = bool(re.search(r"补充|添加|加一句|追加|修改|填充|写入|插入", text))
    if not edit:
        return False
    return bool(
        re.search(DOCUMENT_LINK, text)
        or re.search(r"(?:在|再).{0,40}(?:文档|链接).{0,8}(?:上|里|中)", text)
    )
