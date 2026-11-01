"""文本切分。

为什么不用"每 500 字切一刀"：
- 运维文档是结构化的（现象 / 原因 / 排查 / 处置），按标题切能保住语义单元；
- 一刀切会把"原因"和"处置"切散，检索出来的片段读不懂；
- 但单节太长也要拆，否则一段里塞了三四个知识点，向量被平均掉。

策略：先按 `##` 分节 → 节内按段落聚合到 max_chars → 相邻块保留 overlap。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass


@dataclass(slots=True)
class Chunk:
    id: str
    text: str
    source: str
    section: str

    def to_dict(self) -> dict:
        return {"id": self.id, "text": self.text, "source": self.source, "section": self.section}


def _split_sections(text: str) -> list[tuple[str, str]]:
    """按二级标题分节，返回 [(section_title, body)]。没有标题时整篇算一节。"""
    lines = text.splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_title = "正文"
    current: list[str] = []

    for line in lines:
        if line.startswith("## "):
            if current:
                sections.append((current_title, current))
            current_title = line[3:].strip()
            current = []
        elif line.startswith("# "):
            continue  # 一级标题当文档名，不进正文
        else:
            current.append(line)
    if current:
        sections.append((current_title, current))
    return [(t, "\n".join(b).strip()) for t, b in sections if "\n".join(b).strip()]


def _pack_paragraphs(body: str, max_chars: int, overlap: int) -> list[str]:
    """把段落聚合成不超过 max_chars 的块，相邻块共享 overlap 个字符。"""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    if not paragraphs:
        return []

    blocks: list[str] = []
    buf = ""
    for para in paragraphs:
        if not buf:
            buf = para
        elif len(buf) + len(para) + 1 <= max_chars:
            buf += "\n" + para
        else:
            blocks.append(buf)
            tail = buf[-overlap:] if overlap and len(buf) > overlap else ""
            buf = (tail + "\n" + para).strip() if tail else para
    if buf:
        blocks.append(buf)

    # 单段本身就超长时，硬切
    result: list[str] = []
    for b in blocks:
        if len(b) <= max_chars * 1.5:
            result.append(b)
            continue
        for i in range(0, len(b), max_chars - overlap):
            piece = b[i : i + max_chars]
            if piece.strip():
                result.append(piece.strip())
    return result


def chunk_markdown(
    text: str, source: str, *, max_chars: int = 600, overlap: int = 80
) -> list[Chunk]:
    chunks: list[Chunk] = []
    for section, body in _split_sections(text):
        for i, block in enumerate(_pack_paragraphs(body, max_chars, overlap)):
            digest = hashlib.sha1(f"{source}|{section}|{i}|{block}".encode("utf-8")).hexdigest()[:12]
            # 把「文档名 + 节标题」拼回正文前面：
            # 检索时标题往往是最强的信号，而且 agent 引用时要能说出出处
            prefix = f"【{source} · {section}】" if section != "正文" else f"【{source}】"
            chunks.append(
                Chunk(
                    id=f"{source}#{digest}",
                    text=f"{prefix}\n{block}",
                    source=source,
                    section=section,
                )
            )
    return chunks
