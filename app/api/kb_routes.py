"""租户私有知识库 API。

所有路由都要求认证；tenant_id 只从服务端身份解析，绝不从请求体读取。
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel, Field

from app.auth import require_access
from app.config import get_settings
from app.file_parsers import UnsupportedDocument, extract_text
from app.identity import Identity, get_identity
from app.knowledge_store import get_knowledge_store, safe_upload_name
from app.wiki_service import generate_wiki_draft

router = APIRouter(prefix="/api/kb", tags=["knowledge"], dependencies=[Depends(require_access)])

_ALLOWED_SUFFIXES = {".md", ".markdown", ".txt", ".pdf", ".docx"}


class TextDocument(BaseModel):
    title: str = Field(default="", max_length=120)
    content: str = Field(min_length=1, max_length=2_000_000)
    source_name: str = Field(default="", max_length=200)


class WikiPage(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=2_000_000)
    source_refs: list[str] = Field(default_factory=list)


class WikiGenerate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    topic: str = Field(min_length=1, max_length=1000)


def _doc_view(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": doc.get("id"),
        "title": doc.get("title"),
        "source_name": doc.get("source_name"),
        "mime_type": doc.get("mime_type"),
        "size_bytes": doc.get("size_bytes"),
        "status": doc.get("status"),
        "created_at": doc.get("created_at"),
        "updated_at": doc.get("updated_at"),
    }


@router.get("/documents")
def list_documents(identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    docs = get_knowledge_store().list_documents(identity.tenant_id)
    return {"scope": "private", "tenant_id": identity.tenant_id, "count": len(docs),
            "documents": [_doc_view(d) for d in docs]}


@router.post("/documents", status_code=status.HTTP_201_CREATED)
async def upload_document(
    file: UploadFile = File(...),
    title: str = Form(default=""),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    settings = get_settings()
    name = safe_upload_name(file.filename or "upload.md")
    suffix = Path(name).suffix.lower()
    if suffix not in _ALLOWED_SUFFIXES:
        raise HTTPException(status_code=415, detail="只支持 .md、.markdown、.txt、.pdf、.docx")

    raw = await file.read(settings.kb_max_upload_bytes + 1)
    if len(raw) > settings.kb_max_upload_bytes:
        raise HTTPException(status_code=413, detail="文件超过大小限制")
    try:
        text, parsed_mime = extract_text(name, raw)
    except UnsupportedDocument as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc

    # 先登记源文件，再入库；路径使用服务端生成的唯一名，避免同名覆盖和路径穿越。
    tenant_dir = Path(settings.kb_upload_dir) / identity.tenant_id
    tenant_dir.mkdir(parents=True, exist_ok=True)
    stored = tenant_dir / f"{uuid.uuid4().hex}-{name}"
    stored.write_bytes(raw)

    try:
        result = get_knowledge_store().ingest_text(
            tenant_id=identity.tenant_id,
            owner_id=identity.user_id,
            title=title or name,
            text=text,
            source_name=name,
            mime_type=parsed_mime or file.content_type or "text/markdown",
            source_path=str(stored),
            size_bytes=len(raw),
        )
    except ValueError as exc:
        stored.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if result.get("duplicate"):
        stored.unlink(missing_ok=True)
    return {"document": _doc_view(result), "duplicate": bool(result.get("duplicate"))}


@router.post("/text", status_code=status.HTTP_201_CREATED)
def create_text_document(
    body: TextDocument,
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    try:
        result = get_knowledge_store().ingest_text(
            tenant_id=identity.tenant_id,
            owner_id=identity.user_id,
            title=body.title or body.source_name or "手工知识条目",
            text=body.content,
            source_name=body.source_name or "manual",
            mime_type="text/markdown",
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"document": _doc_view(result), "duplicate": bool(result.get("duplicate"))}


@router.delete("/documents/{document_id}")
def delete_document(document_id: str, identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    if not get_knowledge_store().delete_document(identity.tenant_id, document_id):
        raise HTTPException(status_code=404, detail="文档不存在")
    return {"ok": True, "deleted": document_id}


@router.get("/shared")
def list_shared_documents(identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    """公共知识库只展示目录元数据；正文由聊天检索读取。"""
    docs: list[dict[str, Any]] = []
    for root in (Path("docs"), Path("rag/corpus")):
        if not root.exists():
            continue
        for path in sorted(root.glob("*.md")):
            docs.append({"name": path.name, "path": str(path).replace("\\", "/")})
    return {"scope": "shared", "count": len(docs), "documents": docs}


@router.get("/wiki")
def list_wiki(identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    pages = get_knowledge_store().list_wiki(identity.tenant_id)
    return {"count": len(pages), "pages": pages}


@router.post("/wiki", status_code=status.HTTP_201_CREATED)
def create_wiki(body: WikiPage, identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    try:
        page = get_knowledge_store().create_wiki(
            tenant_id=identity.tenant_id,
            owner_id=identity.user_id,
            title=body.title,
            content=body.content,
            source_refs=body.source_refs,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"page": page}


@router.post("/wiki/generate")
async def generate_wiki(body: WikiGenerate, identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    try:
        return await generate_wiki_draft(
            tenant_id=identity.tenant_id,
            owner_id=identity.user_id,
            title=body.title,
            topic=body.topic,
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"生成 Wiki 失败：{exc}") from exc


@router.post("/wiki/{wiki_id}/publish")
def publish_wiki(wiki_id: str, identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    page = get_knowledge_store().publish_wiki(identity.tenant_id, wiki_id)
    if page is None:
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    return {"page": page}


@router.delete("/wiki/{wiki_id}")
def delete_wiki(wiki_id: str, identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    if not get_knowledge_store().delete_wiki(identity.tenant_id, wiki_id):
        raise HTTPException(status_code=404, detail="Wiki 页面不存在")
    return {"ok": True, "deleted": wiki_id}
