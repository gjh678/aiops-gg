"""租户级私有知识库。

P1 目标：
- 文档按 tenant_id 隔离；
- 支持文本/Markdown 入库、列表、删除；
- 每个租户独立 BM25 检索，不与公共 docs/ 混索引；
- 原始文档落盘留审计，正文与 chunk 落 SQLite。

P2 再补 PDF/Word 解析和 Wiki；P3 再替换/叠加向量检索。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import get_settings
from rag.chunker import chunk_markdown
from rag.lexical import BM25

_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


@dataclass(frozen=True, slots=True)
class KBCitation:
    source: str
    section: str
    text: str
    score: float


class KnowledgeStore:
    def __init__(self, path: str | Path, upload_dir: str | Path | None = None) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.upload_dir = Path(upload_dir or get_settings().kb_upload_dir)
        self._lock = threading.Lock()
        self._cache: dict[str, tuple[int, BM25, list[dict[str, Any]]]] = {}
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS kb_documents (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    source_name TEXT NOT NULL DEFAULT '',
                    mime_type TEXT NOT NULL DEFAULT 'text/markdown',
                    source_path TEXT NOT NULL DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    sha256 TEXT NOT NULL,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ready',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_kb_doc_tenant_sha
                    ON kb_documents(tenant_id, sha256);
                CREATE TABLE IF NOT EXISTS kb_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    document_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    ord INTEGER NOT NULL,
                    section TEXT NOT NULL DEFAULT '',
                    text TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_kb_chunks_tenant
                    ON kb_chunks(tenant_id, document_id, ord);
                CREATE TABLE IF NOT EXISTS kb_wiki_pages (
                    id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    source_refs TEXT NOT NULL DEFAULT '[]',
                    document_id TEXT NOT NULL DEFAULT '',
                    version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_kb_wiki_tenant
                    ON kb_wiki_pages(tenant_id, updated_at);
                """
            )

    @staticmethod
    def _sha256(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @staticmethod
    def _clean_title(value: str, fallback: str = "未命名文档") -> str:
        title = (value or "").strip().replace("\n", " ")[:120]
        return title or fallback[:120]

    def list_documents(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, tenant_id, title, source_name, mime_type, size_bytes,
                       status, created_at, updated_at
                FROM kb_documents WHERE tenant_id=? ORDER BY updated_at DESC
                """,
                (tenant_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_document(self, tenant_id: str, document_id: str) -> dict[str, Any] | None:
        if not _SAFE_ID.match(document_id or ""):
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM kb_documents WHERE id=? AND tenant_id=?",
                (document_id, tenant_id),
            ).fetchone()
        return dict(row) if row else None

    def ingest_text(
        self,
        *,
        tenant_id: str,
        owner_id: str,
        title: str,
        text: str,
        source_name: str = "",
        mime_type: str = "text/markdown",
        source_path: str = "",
        size_bytes: int | None = None,
    ) -> dict[str, Any]:
        tenant_id = (tenant_id or "").strip()
        owner_id = (owner_id or "").strip()
        if not tenant_id or not owner_id:
            raise ValueError("tenant_id / owner_id 不能为空")
        text = (text or "").replace("\x00", "").strip()
        if not text:
            raise ValueError("文档内容不能为空")
        if len(text.encode("utf-8")) > get_settings().kb_max_upload_bytes:
            raise ValueError("文档内容超过大小限制")
        title = self._clean_title(title, source_name)
        digest = self._sha256(text)
        existing = self._find_by_sha(tenant_id, digest)
        if existing:
            return {**existing, "duplicate": True}

        doc_id = uuid.uuid4().hex
        at = _now()
        chunks = chunk_markdown(text, source=title, max_chars=700, overlap=80)
        if not chunks:
            chunks = chunk_markdown(f"## 正文\n{text}", source=title, max_chars=700, overlap=80)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kb_documents(
                    id, tenant_id, owner_id, title, source_name, mime_type, source_path,
                    size_bytes, sha256, content, status, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    doc_id, tenant_id, owner_id, title, source_name[:255], mime_type,
                    source_path[:500], int(size_bytes if size_bytes is not None else len(text.encode("utf-8"))),
                    digest, text, "ready", at, at,
                ),
            )
            conn.executemany(
                "INSERT INTO kb_chunks(document_id, tenant_id, ord, section, text) VALUES(?,?,?,?,?)",
                [(doc_id, tenant_id, i, c.section, c.text) for i, c in enumerate(chunks)],
            )
        self._cache.pop(tenant_id, None)
        return {**self.get_document(tenant_id, doc_id), "duplicate": False}

    def _find_by_sha(self, tenant_id: str, digest: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM kb_documents WHERE tenant_id=? AND sha256=?",
                (tenant_id, digest),
            ).fetchone()
        return dict(row) if row else None

    def delete_document(self, tenant_id: str, document_id: str) -> bool:
        if not _SAFE_ID.match(document_id or ""):
            return False
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT source_path FROM kb_documents WHERE id=? AND tenant_id=?",
                (document_id, tenant_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM kb_chunks WHERE document_id=? AND tenant_id=?", (document_id, tenant_id))
            conn.execute("DELETE FROM kb_documents WHERE id=? AND tenant_id=?", (document_id, tenant_id))
        self._cache.pop(tenant_id, None)
        # 只删除自己登记的源文件，路径必须位于 upload_dir 内
        source_path = (row["source_path"] or "").strip()
        if source_path:
            try:
                p = Path(source_path).resolve()
                root = self.upload_dir.resolve()
                if p.is_relative_to(root) and p.is_file():
                    p.unlink()
            except (OSError, ValueError):
                pass
        return True

    def list_wiki(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, tenant_id, title, status, version, source_refs, "
                "created_at, updated_at FROM kb_wiki_pages "
                "WHERE tenant_id=? ORDER BY updated_at DESC",
                (tenant_id,),
            ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            try:
                item["source_refs"] = json.loads(item.get("source_refs") or "[]")
            except json.JSONDecodeError:
                item["source_refs"] = []
            out.append(item)
        return out

    def get_wiki(self, tenant_id: str, wiki_id: str) -> dict[str, Any] | None:
        if not _SAFE_ID.match(wiki_id or ""):
            return None
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM kb_wiki_pages WHERE id=? AND tenant_id=?",
                (wiki_id, tenant_id),
            ).fetchone()
        return dict(row) if row else None

    def create_wiki(
        self,
        *,
        tenant_id: str,
        owner_id: str,
        title: str,
        content: str,
        source_refs: list[str] | None = None,
    ) -> dict[str, Any]:
        title = self._clean_title(title, "未命名 Wiki")
        content = (content or "").strip()
        if not content:
            raise ValueError("Wiki 内容不能为空")
        wiki_id = uuid.uuid4().hex
        at = _now()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO kb_wiki_pages(
                    id, tenant_id, owner_id, title, content, status,
                    source_refs, document_id, version, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
                """,
                (wiki_id, tenant_id, owner_id, title, content, "draft",
                 json.dumps(source_refs or [], ensure_ascii=False), "", 1, at, at),
            )
        return self.get_wiki(tenant_id, wiki_id) or {}

    def publish_wiki(self, tenant_id: str, wiki_id: str) -> dict[str, Any] | None:
        wiki = self.get_wiki(tenant_id, wiki_id)
        if wiki is None:
            return None
        # 先删掉旧 document/chunks，避免编辑后仍召回旧版本
        if wiki.get("document_id"):
            self.delete_document(tenant_id, str(wiki["document_id"]))
        document = self.ingest_text(
            tenant_id=tenant_id,
            owner_id=wiki["owner_id"],
            title=wiki["title"],
            text=wiki["content"],
            source_name="wiki",
            mime_type="text/markdown",
        )
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE kb_wiki_pages SET status='published', document_id=?, "
                "version=version+1, updated_at=? WHERE id=? AND tenant_id=?",
                (document["id"], _now(), wiki_id, tenant_id),
            )
        return self.get_wiki(tenant_id, wiki_id)

    def delete_wiki(self, tenant_id: str, wiki_id: str) -> bool:
        wiki = self.get_wiki(tenant_id, wiki_id)
        if wiki is None:
            return False
        if wiki.get("document_id"):
            self.delete_document(tenant_id, str(wiki["document_id"]))
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM kb_wiki_pages WHERE id=? AND tenant_id=?", (wiki_id, tenant_id))
        return True

    def _tenant_index(self, tenant_id: str) -> tuple[BM25, list[dict[str, Any]]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, document_id, section, text FROM kb_chunks WHERE tenant_id=? ORDER BY document_id, ord",
                (tenant_id,),
            ).fetchall()
        chunks = [dict(row) for row in rows]
        version = len(chunks)
        cached = self._cache.get(tenant_id)
        if cached and cached[0] == version:
            return cached[1], cached[2]
        bm25 = BM25([f"{c['section']} {c['text']}" for c in chunks])
        self._cache[tenant_id] = (version, bm25, chunks)
        return bm25, chunks

    def search(self, tenant_id: str, query: str, *, top_k: int = 4) -> list[KBCitation]:
        query = (query or "").strip()
        if not query or not tenant_id:
            return []
        bm25, chunks = self._tenant_index(tenant_id)
        hits = bm25.search(query, top_k=max(top_k * 3, 8))
        out: list[KBCitation] = []
        with self._connect() as conn:
            for idx, score in hits:
                if idx >= len(chunks):
                    continue
                chunk = chunks[idx]
                doc = conn.execute(
                    "SELECT title FROM kb_documents WHERE id=? AND tenant_id=?",
                    (chunk["document_id"], tenant_id),
                ).fetchone()
                title = doc["title"] if doc else "未命名文档"
                out.append(
                    KBCitation(
                        source=f"私人知识库/{title}",
                        section=chunk.get("section") or "正文",
                        text=chunk["text"],
                        score=score,
                    )
                )
                if len(out) >= top_k:
                    break
        return out

    async def search_vector(
        self, tenant_id: str, query: str, *, top_k: int = 3
    ) -> list[KBCitation]:
        """可选的向量召回；只有显式开启且 embedding 可用时才走这里。

        BM25 仍是默认路径。这里不做“伪向量”：embedding 失败直接返回空，
        由调用方保留 BM25 结果。
        """
        settings = get_settings()
        if not settings.kb_vector_enabled or not (query or "").strip():
            return []
        _, chunks = self._tenant_index(tenant_id)
        if not chunks:
            return []
        chunks = chunks[: settings.kb_vector_max_chunks]
        try:
            from rag.embedder import Embedder

            vectors = await Embedder(
                model=settings.embedding_model,
                cache_path=settings.embedding_cache_path,
            ).embed([query] + [c["text"] for c in chunks])
        except Exception:
            return []
        if len(vectors) != len(chunks) + 1:
            return []
        query_vec = vectors[0]
        q_norm = sum(x * x for x in query_vec) ** 0.5
        if not q_norm:
            return []
        scored: list[tuple[float, dict[str, Any]]] = []
        for vec, chunk in zip(vectors[1:], chunks):
            norm = sum(x * x for x in vec) ** 0.5
            if not norm:
                continue
            score = sum(a * b for a, b in zip(query_vec, vec)) / (q_norm * norm)
            scored.append((score, chunk))
        scored.sort(key=lambda pair: pair[0], reverse=True)
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title FROM kb_documents WHERE tenant_id=?",
                (tenant_id,),
            ).fetchall()
        titles = {row["id"]: row["title"] for row in rows}
        return [
            KBCitation(
                source=f"私人知识库/{titles.get(c['document_id'], '未命名文档')}",
                section=c.get("section") or "正文",
                text=c["text"],
                score=float(score),
            )
            for score, c in scored[: max(1, top_k)]
        ]


_STORE: KnowledgeStore | None = None


def get_knowledge_store() -> KnowledgeStore:
    global _STORE
    if _STORE is None:
        settings = get_settings()
        _STORE = KnowledgeStore(settings.kb_db_path, settings.kb_upload_dir)
    return _STORE


def safe_upload_name(name: str) -> str:
    base = Path(name or "upload.md").name
    base = re.sub(r"[^A-Za-z0-9_.\-\u4e00-\u9fff]+", "_", base)
    return base[:120] or "upload.md"
