# -*- coding: utf-8 -*-
"""Markdown 切块：按标题定位章节，按空行切段落。

每个块保留 `doc_id / title / section / source_path`，供检索结果生成引用。
不引入分词或向量依赖，纯标准库即可运行。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*$")
_MAX_CHARS = 1200


@dataclass(frozen=True)
class Chunk:
    id: str
    doc_id: str
    title: str
    section: str
    text: str
    source_path: str
    ordinal: int

    def citation(self) -> str:
        section = self.section or "正文"
        return f"[{self.doc_id} §{section}]"


def chunk_markdown(text: str, *, doc_id: str, source_path: str) -> list[Chunk]:
    """把一篇 Markdown 切成段落块；标题本身不单独成块。"""
    title = ""
    section = ""
    chunks: list[Chunk] = []
    buffer: list[str] = []

    def flush() -> None:
        nonlocal buffer
        body = "\n".join(buffer).strip()
        buffer = []
        if not body:
            return
        for piece in _split_long(body):
            ordinal = len(chunks)
            heading = title or doc_id
            chunks.append(Chunk(
                id=f"{doc_id}#{ordinal}",
                doc_id=doc_id,
                title=heading,
                section=section or "导语",
                text=piece,
                source_path=source_path,
                ordinal=ordinal,
            ))

    for raw in text.splitlines():
        line = raw.rstrip()
        match = _HEADING.match(line)
        if match:
            flush()
            heading = match.group(2).strip()
            level = len(match.group(1))
            if level == 1 and not title:
                title = heading
                section = heading
            else:
                section = heading
            continue
        if not line.strip() or line.strip() == "---":
            flush()
            continue
        buffer.append(line)
    flush()
    return chunks


def _split_long(text: str) -> list[str]:
    if len(text) <= _MAX_CHARS:
        return [text]
    return [text[i:i + _MAX_CHARS] for i in range(0, len(text), _MAX_CHARS)]


def load_markdown_dir(root: str | Path) -> list[Chunk]:
    """加载目录下所有 .md（按文件名排序），每个文件一个 doc_id。"""
    base = Path(root)
    chunks: list[Chunk] = []
    for path in sorted(base.glob("*.md")):
        text = path.read_text(encoding="utf-8", errors="replace")
        chunks.extend(chunk_markdown(
            text, doc_id=path.stem, source_path=str(path),
        ))
    return chunks
