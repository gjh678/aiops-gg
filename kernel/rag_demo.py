# -*- coding: utf-8 -*-
"""本地 RAG 检索演示 CLI（离线，不调 LLM、不联网）。

用法（任意 cwd）::

    python kernel/rag_demo.py --query "上次 carts-db 怎么处理" --top-k 3
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from aiops.rag import HybridRetriever, format_hit

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="本地知识库混合检索（BM25 + 向量 + RRF）")
    parser.add_argument("--kb", default=None, help="知识库目录（默认 <仓库根>/ops/kb）")
    parser.add_argument("--query", default="上次 carts-db 怎么处理", help="检索问题")
    parser.add_argument("--top-k", type=int, default=3, help="返回条数（默认 3）")
    args = parser.parse_args(argv)

    kb = Path(args.kb).expanduser().resolve() if args.kb else PROJECT_ROOT / "ops" / "kb"
    if not kb.is_dir():
        print(f"[错误] 知识库目录不存在：{kb}")
        return 2
    try:
        retriever = HybridRetriever.from_dir(kb)
        hits = retriever.search(args.query, top_k=args.top_k)
    except ValueError as e:
        print(f"[错误] {e}")
        return 2

    print(f"知识库：{kb}")
    print(f"查询：{args.query}")
    print(f"命中：{len(hits)}（hashing embedder 仅用于离线测试，不是语义模型）")
    if not hits:
        print("（无命中）")
        return 0
    for index, hit in enumerate(hits, start=1):
        print(f"\n#{index} " + format_hit(hit))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
