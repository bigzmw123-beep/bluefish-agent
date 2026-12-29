"""User-authorized document snapshots, independent of chat ingestion."""
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.parse import urlparse

from .feishu_reader import LarkCLI, ReadError


class FeishuDocuments:
    def __init__(self, cli: LarkCLI, root: Path):
        self.cli = cli
        self.root = root.resolve() / "documents"
        # MSIX-local data roots plus account/document hashes can exceed MAX_PATH.
        # Preserve full account isolation and digest names using native long paths.
        if os.name == 'nt' and not str(self.root).startswith('\\\\?\\'):
            value=str(self.root)
            self.root=Path('\\\\?\\UNC\\'+value[2:] if value.startswith('\\\\') else '\\\\?\\'+value)

    def fetch(self, url: str, outline: bool = False) -> dict:
        parsed = urlparse(url.strip())
        host = parsed.hostname or ""
        allowed = any(host == domain or host.endswith("." + domain)
                      for domain in ("feishu.cn", "larksuite.com"))
        if (parsed.scheme != "https" or not allowed or parsed.username or parsed.password
                or parsed.port not in (None, 443)
                or not re.fullmatch(r"/(docx|wiki)/[A-Za-z0-9_-]+/?", parsed.path)):
            raise ReadError("请填写飞书文档或知识库的 HTTPS 链接；表格和多维表格需另接专用接口")
        account, _ = self.cli.account()
        args = ["docs", "+fetch", "--as", "user", "--doc", url.strip(), "--doc-format", "markdown"]
        if outline:
            args += ["--scope", "outline", "--max-depth", "3"]
        response = self.cli.call(*args)
        document = response.get("data", {}).get("document")
        if not isinstance(document, dict) or not isinstance(document.get("content"), str):
            raise ReadError("文档返回格式异常；没有保存快照")
        if self.cli.account()[0] != account:
            raise ReadError("账号已变更；没有保存快照")
        directory = self.root / account
        directory.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha256((host + parsed.path + str(outline)).encode()).hexdigest()
        path = directory / (key + ".json")
        temporary = path.with_suffix(".tmp")
        response["source_url"] = url.strip()
        temporary.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)
        return {"content": document["content"], "path": str(path), "outline": outline}
