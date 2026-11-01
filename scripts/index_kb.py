"""建索引 + 三种检索模式对比。

用法：
    .venv/Scripts/python.exe scripts/index_kb.py            # 建索引并试查
    .venv/Scripts/python.exe scripts/index_kb.py --rebuild  # 清空重建
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rag.pipeline import KnowledgeBase  # noqa: E402

PROBES = [
    "CPU 使用率打满了，怎么定位是哪个进程",
    "容器一直在重启，退出码 137",
    "磁盘空间不足，但 du 加起来对不上 df",
    "/dev/shm 占用很高是什么原因",
    "监控图表出现断档，target 显示 down",
]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--rebuild", action="store_true")
    parser.add_argument("--top-k", type=int, default=3)
    args = parser.parse_args()

    store_path = Path("artifacts/kb/index.json")
    if args.rebuild and store_path.exists():
        store_path.unlink()
        print("已清空旧索引")

    kb = KnowledgeBase(store_path=store_path)
    stats = await kb.index_texts(
        [(p.stem, p.read_text(encoding="utf-8")) for p in sorted(Path("rag/corpus").glob("*.md"))]
    )
    print("索引结果:", stats, f"| 当前 chunk 总数: {len(kb)}")

    for q in PROBES:
        print(f"\n=== {q}")
        for mode in ("vector", "bm25", "hybrid"):
            hits = await kb.search(q, top_k=args.top_k, mode=mode)
            names = [f"{h.chunk.source}/{h.chunk.section}({h.score:.4f})" for h in hits]
            print(f"  {mode:<7} {' | '.join(names)}")


if __name__ == "__main__":
    asyncio.run(main())
