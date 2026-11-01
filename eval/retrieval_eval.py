"""检索评测：三种模式的 Hit@1 / Hit@3 / MRR。

为什么必须做这件事：
- "能检索到"和"检索得好"是两回事，前者看一眼就行，后者要指标；
- 面试问"你的 RAG 召回率多少"，答不出数字等于没做过；
- 分 keyword / semantic 两类看，才能说清"混合检索到底帮了谁"。

用法：
    .venv/Scripts/python.exe eval/retrieval_eval.py
    .venv/Scripts/python.exe eval/retrieval_eval.py --top-k 5
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from rag.pipeline import KnowledgeBase  # noqa: E402

MODES = ("vector", "bm25", "hybrid")


def metrics(rows: list[dict]) -> dict:
    n = len(rows)
    if n == 0:
        return {"n": 0, "hit@1": 0.0, "hit@3": 0.0, "mrr": 0.0}
    hit1 = sum(1 for r in rows if r["rank"] == 1) / n
    hit3 = sum(1 for r in rows if r["rank"] is not None) / n
    mrr = sum((1.0 / r["rank"]) if r["rank"] else 0.0 for r in rows) / n
    return {"n": n, "hit@1": round(hit1, 3), "hit@3": round(hit3, 3), "mrr": round(mrr, 3)}


async def evaluate(kb: KnowledgeBase, items: list[dict], mode: str, top_k: int) -> list[dict]:
    rows = []
    for item in items:
        if mode == "hybrid+rerank":
            hits = await kb.search(item["q"], top_k=top_k, mode="hybrid", rerank=True)
        else:
            hits = await kb.search(item["q"], top_k=top_k, mode=mode)
        sources = [h.chunk.source for h in hits]
        rank = next((i + 1 for i, s in enumerate(sources) if s == item["expect"]), None)
        rows.append(
            {
                "q": item["q"],
                "expect": item["expect"],
                "type": item.get("type", "unknown"),
                "rank": rank,
                "top": sources,
            }
        )
    return rows


def fmt_table(results: dict[str, list[dict]]) -> str:
    lines = ["| 模式 | Hit@1 | Hit@3 | MRR |", "|---|---|---|---|"]
    for mode, rows in results.items():
        m = metrics(rows)
        lines.append(f"| {mode} | {m['hit@1']:.0%} | {m['hit@3']:.0%} | {m['mrr']:.3f} |")
    return "\n".join(lines)


def fmt_by_type(results: dict[str, list[dict]]) -> str:
    lines = ["| 模式 | 类型 | 样本 | Hit@1 | Hit@3 | MRR |", "|---|---|---|---|---|---|"]
    for mode, rows in results.items():
        for t in ("keyword", "semantic"):
            sub = [r for r in rows if r["type"] == t]
            m = metrics(sub)
            if m["n"]:
                lines.append(
                    f"| {mode} | {t} | {m['n']} | {m['hit@1']:.0%} | {m['hit@3']:.0%} | {m['mrr']:.3f} |"
                )
    return "\n".join(lines)


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--top-k", type=int, default=3)
    parser.add_argument("--qa", default="eval/qa_set.json", help="QA 集路径")
    parser.add_argument("--rerank", action="store_true", help="额外评测 hybrid+LLM 重排")
    parser.add_argument("--show-misses", action="store_true", help="打印每个模式的失败样本")
    args = parser.parse_args()

    modes = list(MODES) + (["hybrid+rerank"] if args.rerank else [])

    qa_path = Path(args.qa)
    if not qa_path.exists():
        print(f"找不到 {qa_path}", file=sys.stderr)
        return 2
    items = json.loads(qa_path.read_text(encoding="utf-8"))["items"]

    kb = KnowledgeBase()
    if len(kb) == 0:
        print("知识库为空，请先运行 scripts/index_kb.py", file=sys.stderr)
        return 2

    print(f"QA 集：{len(items)} 条 | 索引 chunk 数：{len(kb)} | top_k={args.top_k}\n")

    started = time.time()
    results: dict[str, list[dict]] = {}
    for mode in modes:
        results[mode] = await evaluate(kb, items, mode, args.top_k)
        print(f"  {mode} 评测完成", flush=True)

    print("\n### 总体\n")
    print(fmt_table(results))
    print("\n### 分问题类型\n")
    print(fmt_by_type(results))

    if args.show_misses:
        for mode, rows in results.items():
            misses = [r for r in rows if r["rank"] is None or r["rank"] > 1]
            if not misses:
                continue
            print(f"\n### {mode} 未命中第一的样本（{len(misses)} 条）")
            for r in misses[:8]:
                print(f"  rank={r['rank']} 期望={r['expect']} 实际={r['top'][:2]} ← {r['q']}")

    out = Path("eval/results") / f"retrieval_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(
            {
                "top_k": args.top_k,
                "n_items": len(items),
                "chunks": len(kb),
                "summary": {m: metrics(rows) for m, rows in results.items()},
                "by_type": {
                    m: {t: metrics([r for r in rows if r["type"] == t]) for t in ("keyword", "semantic")}
                    for m, rows in results.items()
                },
                "details": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n耗时 {time.time() - started:.1f}s，结果已保存 {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
