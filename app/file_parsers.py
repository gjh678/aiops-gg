"""文档解析适配层。

P2 先支持 Markdown / 纯文本，PDF / Word 通过可选依赖启用。
没有安装对应依赖时明确返回 415，不把二进制文件当文本硬塞进知识库。
"""

from __future__ import annotations

import io
from pathlib import Path


class UnsupportedDocument(Exception):
    pass


def extract_text(filename: str, raw: bytes) -> tuple[str, str]:
    """返回 (文本, mime_type)。异常会由 API 转成 415/400。"""
    name = Path(filename or "upload").name
    suffix = Path(name).suffix.lower()
    if suffix in {".md", ".markdown", ".txt"}:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError as exc:
                raise UnsupportedDocument("文件不是 UTF-8 文本") from exc
        return text.replace("\x00", ""), "text/markdown" if suffix != ".txt" else "text/plain"

    if suffix == ".pdf":
        try:
            from pypdf import PdfReader  # type: ignore
        except ImportError as exc:
            raise UnsupportedDocument("PDF 解析依赖未安装，请安装 pypdf") from exc
        try:
            reader = PdfReader(io.BytesIO(raw))
            text = "\n\n".join(page.extract_text() or "" for page in reader.pages)
        except Exception as exc:
            raise UnsupportedDocument("PDF 解析失败") from exc
        if not text.strip():
            raise UnsupportedDocument("PDF 未提取到文本（可能是扫描件）")
        return text, "application/pdf"

    if suffix == ".docx":
        try:
            import docx  # type: ignore
        except ImportError as exc:
            raise UnsupportedDocument("Word 解析依赖未安装，请安装 python-docx") from exc
        try:
            document = docx.Document(io.BytesIO(raw))
            text = "\n\n".join(p.text for p in document.paragraphs if p.text.strip())
        except Exception as exc:
            raise UnsupportedDocument("Word 解析失败") from exc
        if not text.strip():
            raise UnsupportedDocument("Word 未提取到正文")
        return text, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    raise UnsupportedDocument("只支持 .md、.markdown、.txt、.pdf、.docx")
