"""Reusable, task-scoped material requests and an incremental metadata-only catalog."""

import hashlib
import json
from pathlib import Path
import re
import time
import threading
from ...feishu_reader import ReadError
from ...path_utils import native_path
from .document_search import document_queries
from .settings import DEFAULT_LIMITS


class MaterialService:
    def __init__(self, inbox, api, limits=DEFAULT_LIMITS):
        self.inbox, self.api = inbox, api
        self.limits = limits
        self.sync_lock = threading.Lock()
        with inbox.db() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS material_requests(account TEXT,task TEXT,request TEXT,state TEXT,data TEXT,PRIMARY KEY(account,task,request));
                CREATE TABLE IF NOT EXISTS material_catalog(account TEXT,source TEXT,title TEXT,preview TEXT,data TEXT,updated REAL,PRIMARY KEY(account,source));
                CREATE TABLE IF NOT EXISTS catalog_pages(account TEXT,kind TEXT,space TEXT,parent TEXT,page TEXT,state TEXT,updated REAL,PRIMARY KEY(account,kind,space,parent,page));
            """)

    def request(self, account, task, need, origin="requester", execution=""):
        key = hashlib.sha256(
            json.dumps([need, origin, execution], sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:24]
        with self.inbox.db() as db:
            db.execute(
                "INSERT OR IGNORE INTO material_requests VALUES(?,?,?,?,?)",
                (
                    account,
                    task,
                    key,
                    "searching",
                    json.dumps(
                        {
                            "need": need,
                            "origin": origin,
                            "execution": execution,
                            "sources": [],
                            "created": time.time(),
                        },
                        ensure_ascii=False,
                    ),
                ),
            )
        return key

    def record(self, account, task, request, state, source=None):
        with self.inbox.db() as db:
            row = db.execute(
                "SELECT data FROM material_requests WHERE account=? AND task=? AND request=?",
                (account, task, request),
            ).fetchone()
            if not row:
                raise ReadError("资料子任务不存在")
            data = json.loads(row[0])
            if source and source not in data["sources"]:
                data["sources"].append(source)
            db.execute(
                "UPDATE material_requests SET state=?,data=? WHERE account=? AND task=? AND request=? AND state!='cancelled'",
                (state, json.dumps(data, ensure_ascii=False), account, task, request),
            )

    def index(self, account, url, title="", preview="", metadata=None):
        # User-level catalog can aid discovery. Sharing is still checked at delivery.
        with self.inbox.db() as db:
            db.execute(
                "INSERT INTO material_catalog VALUES(?,?,?,?,?,?) ON CONFLICT(account,source) DO UPDATE SET title=coalesce(nullif(excluded.title,''),material_catalog.title),preview=CASE WHEN ? THEN excluded.preview ELSE coalesce(nullif(material_catalog.preview,''),excluded.preview) END,data=CASE WHEN ? THEN excluded.data ELSE material_catalog.data END,updated=excluded.updated",
                (
                    account,
                    url,
                    title[:500],
                    preview[:16000],
                    json.dumps(metadata or {}, ensure_ascii=False),
                    time.time(),
                    metadata is None,
                    metadata is not None,
                ),
            )

    def search(self, account, query):
        variants = document_queries(query)
        words = [w for w in re.split(r"\s+", variants[-1] if variants else query.strip()) if w][:8]
        if not words:
            return []
        # No filesystem walks or full-document reads at query time.
        clauses = " OR ".join(
            "(instr(lower(title),?)>0 OR instr(lower(preview),?)>0)" for _ in words
        )
        params = [x for word in words for x in (word.lower(), word.lower())]
        with self.inbox.db() as db:
            rows = db.execute(
                "SELECT source,title,preview,data FROM material_catalog WHERE account=? AND ("
                + clauses
                + ") ORDER BY updated DESC LIMIT 10",
                [account, *params],
            ).fetchall()
        output = []
        for row in rows:
            metadata = json.loads(row[3])
            item = {"url": row[0], "title": row[1], "preview": row[2][:1000]}
            if isinstance(metadata, dict) and metadata.get("owner_id"):
                item["result_meta"] = {
                    k: metadata[k]
                    for k in ("owner_id", "owner_name", "doc_types", "update_time")
                    if k in metadata
                }
                item["result_meta"]["url"] = row[0]
            output.append(item)
        return output

    def tick(self):
        with self.sync_lock:
            return self._tick()

    def refresh(self, max_pages=None):
        max_pages = self.limits.catalog_query_pages if max_pages is None else max_pages
        account, _ = self.inbox.reader.cli.account()
        with self.inbox.db() as db:
            db.execute(
                "UPDATE catalog_pages SET state='queued' WHERE account=? AND state='done' AND updated<?",
                (account, time.time() - self.limits.catalog_query_cache_seconds),
            )
        count = 0
        for _ in range(max_pages):
            if not self.tick():
                break
            count += 1
        return count

    def _tick(self):
        """One metadata page per tick, persisted progress, no body traversal."""
        account, _ = self.inbox.reader.cli.account()
        with self.inbox.db() as db:
            db.execute(
                "INSERT OR IGNORE INTO catalog_pages VALUES(?,'spaces','','','','queued',0)",
                (account,),
            )
            queued = db.execute(
                "SELECT 1 FROM catalog_pages WHERE account=? AND state='queued'", (account,)
            ).fetchone()
            if not queued:
                db.execute(
                    "UPDATE catalog_pages SET state='queued' WHERE account=? AND updated<? AND state='done'",
                    (account, time.time() - self.limits.catalog_refresh_seconds),
                )
            row = db.execute(
                "SELECT * FROM catalog_pages WHERE account=? AND state='queued' ORDER BY updated LIMIT 1",
                (account,),
            ).fetchone()
        if not row:
            return False
        result = self.api.catalog_page(row["kind"], row["space"], row["parent"], row["page"])
        if self.inbox.reader.cli.account()[0] != account:
            raise ReadError("索引期间账号已变化")
        with self.inbox.db() as db:
            if row["kind"] == "spaces":
                for space in result.get("items", []):
                    sid = space.get("space_id")
                    if sid:
                        db.execute(
                            "INSERT OR IGNORE INTO catalog_pages VALUES(?,'nodes',?,'','','queued',0)",
                            (account, sid),
                        )
            else:
                for node in result.get("items", []):
                    token = node.get("node_token")
                    if not token:
                        continue
                    # Tokens, titles and versions only. Obtain canonical links from actual search.
                    source = "https://feishu.cn/wiki/" + token
                    db.execute(
                        "INSERT INTO material_catalog VALUES(?,?,?,?,?,?) ON CONFLICT(account,source) DO UPDATE SET title=excluded.title,data=excluded.data,updated=excluded.updated",
                        (
                            account,
                            source,
                            node.get("title", ""),
                            " ",
                            json.dumps(node, ensure_ascii=False),
                            time.time(),
                        ),
                    )
                    if node.get("has_child"):
                        db.execute(
                            "INSERT OR IGNORE INTO catalog_pages VALUES(?,'nodes',?,?,'','queued',0)",
                            (account, row["space"], token),
                        )
            if result.get("has_more") and result.get("page_token"):
                db.execute(
                    "INSERT OR IGNORE INTO catalog_pages VALUES(?,?,?,?,?,'queued',0)",
                    (account, row["kind"], row["space"], row["parent"], result["page_token"]),
                )
            db.execute(
                "UPDATE catalog_pages SET state='done',updated=? WHERE account=? AND kind=? AND space=? AND parent=? AND page=?",
                (time.time(), account, row["kind"], row["space"], row["parent"], row["page"]),
            )
        return True

    def bootstrap_snapshots(self, documents):
        account, _ = self.inbox.reader.cli.account()
        marker = "snapshots:" + account
        with self.inbox.db() as db:
            if db.execute(
                "SELECT 1 FROM material_catalog WHERE account=? AND source=?", (account, marker)
            ).fetchone():
                return
        for path in (documents.root / account).glob("*.json"):
            try:
                saved = json.loads(path.read_text(encoding="utf-8"))
                doc = saved.get("data", {}).get("document", {})
                if saved.get("source_url"):
                    self.index(
                        account, saved["source_url"], doc.get("title", ""), doc.get("content", "")
                    )
            except (OSError, ValueError):
                continue
        self.index(account, marker, "", "", "")

    def stage(self, account, task, request, documents, root):
        """Immutable source/version manifest; caller passes already verified, authorized material."""
        if not re.fullmatch(r"[a-f0-9]{32}", task):
            raise ReadError("任务编号无效")
        directory = native_path(Path(root) / account / task / "materials" / request)
        directory.mkdir(parents=True, exist_ok=True)
        manifest = []
        for document in documents:
            content = document["content"]
            digest = hashlib.sha256(content.encode()).hexdigest()
            path = directory / (digest + ".md")
            if not path.exists():
                path.write_text(content, encoding="utf-8")
            manifest.append(
                {
                    "path": str(path),
                    "sha256": digest,
                    "source": document["url"],
                    "version": document.get("version", ""),
                    "verified_quote": document.get("quote", ""),
                }
            )
        temporary = directory / "manifest.tmp"
        temporary.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(directory / "manifest.json")
        self.record(account, task, request, "ready", {"manifest": str(directory / "manifest.json")})
        return manifest
