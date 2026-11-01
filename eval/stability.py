"""稳定性测试：同一案例重复 N 次。

为什么需要它：
- 单次 PASS 说明不了什么。评测里已经出现过同一案例两轮结果不同的情况；
- 面试会问"你的 agent 稳定吗"，答案不能是"跑通过一次"；
- 真正该报的是**通过率 + 方差**，而不是一个孤零零的 4/5。

用法：
    .venv/bin/python eval/stability.py --case 001_cpu_hog --repeats 6
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from harness import RESULTS_DIR, load_cases, run_case  # noqa: E402


def read_token() -> str:
    env_file = Path("/root/aiops/.env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("ACCESS_TOKEN="):
                return line.split("=", 1)[1].strip()
    import os

    return os.environ.get("ACCESS_TOKEN", "")


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--case", default="001_cpu_hog")
    parser.add_argument("--repeats", type=int, default=6)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    cases = load_cases([args.case])
    if not cases:
        print(f"找不到案例 {args.case}", file=sys.stderr)
        return 2
    case = cases[0]

    token = read_token()
    if not token:
        print("缺少 ACCESS_TOKEN", file=sys.stderr)
        return 2

    print(f"稳定性测试：{case['id']} × {args.repeats} 次", flush=True)
    started = time.time()
    rows = []

    async with httpx.AsyncClient() as client:
        for i in range(1, args.repeats + 1):
            r = await run_case(client, args.base_url, token, case, i, args.repeats)
            rows.append(r)
            if i < args.repeats:
                await asyncio.sleep(3)  # 给系统一点冷却时间

    elapsed = round(time.time() - started, 1)
    strict = [r for r in rows if r.get("verdict") == "pass"]
    partial = [r for r in rows if r.get("verdict") == "partial"]
    n = len(rows)
    rate = len(strict) / n if n else 0.0
    direction_rate = (len(strict) + len(partial)) / n if n else 0.0

    # 伯努利方差与标准误：p(1-p) / sqrt(n)
    variance = rate * (1 - rate)
    stderr = (variance / n) ** 0.5 if n else 0.0

    valid = [r for r in rows if r.get("steps")]
    steps = [r["steps"] for r in valid]
    lat = [r["latency_s"] for r in valid]
    cost = [r["cost_usd"] for r in valid]

    def stats(xs):
        if not xs:
            return (0, 0, 0)
        return (
            round(statistics.mean(xs), 2),
            round(min(xs), 2),
            round(max(xs), 2),
        )

    s_mean, s_min, s_max = stats(steps)
    l_mean, l_min, l_max = stats(lat)
    c_mean, c_min, c_max = stats(cost)

    print("\n" + "=" * 62)
    print(f"严格通过：{len(strict)}/{n} = {rate * 100:.0f}%   "
          f"方向正确：{len(strict) + len(partial)}/{n} = {direction_rate * 100:.0f}%")
    print(f"方差  ：{variance:.3f}（伯努利 p(1-p)）  标准误：{stderr:.3f}")
    print(f"步数  ：均值 {s_mean}（{s_min}–{s_max}）")
    print(f"耗时  ：均值 {l_mean}s（{l_min}–{l_max}s）")
    print(f"成本  ：均值 ${c_mean:.6f}（${c_min:.6f}–${c_max:.6f}）")
    print(f"总耗时：{elapsed}s")
    print("=" * 62)
    for i, r in enumerate(rows, 1):
        mark = {"pass": "PASS", "partial": "PART", "fail": "FAIL"}.get(r.get("verdict", "fail"), "FAIL")
        root = (r.get("root_cause") or "(空)")[:52]
        print(f"  #{i:<2} {mark}  {r.get('steps', 0)}步 {r.get('latency_s', 0)}s  {root}")

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"stability_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(
        json.dumps(
            {
                "case": case["id"],
                "repeats": n,
                "strict_pass": len(strict),
                "partial": len(partial),
                "rate": rate,
                "direction_rate": direction_rate,
                "variance": variance,
                "stderr": stderr,
                "steps": {"mean": s_mean, "min": s_min, "max": s_max},
                "latency_s": {"mean": l_mean, "min": l_min, "max": l_max},
                "cost_usd": {"mean": c_mean, "min": c_min, "max": c_max},
                "elapsed_s": elapsed,
                "runs": rows,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"\n结果已保存：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
