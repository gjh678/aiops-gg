"""评测 harness：注入故障 → 等指标反映 → 让 agent 诊断 → 打分。

用法（在服务器上跑，因为要注入故障）：
    cd /root/aiops
    .venv/bin/python eval/harness.py                    # 跑全部
    .venv/bin/python eval/harness.py --only 001_cpu_hog # 只跑一个
    .venv/bin/python eval/harness.py --dry-run          # 只校验配置

判分口径（先粗后细）：
- 命中：root_cause 或 evidence 里出现 expect_any 中任一关键词
- 误报：出现 reject_if 中的说法（如"一切正常"），即使命中关键词也算失败
- 这个口径会被质疑"太宽"，所以报告里同时给出原始结论，便于人工复核
"""

from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

import httpx

CASES_DIR = Path(__file__).resolve().parent / "cases"
RESULTS_DIR = Path(__file__).resolve().parent / "results"


def load_cases(only: list[str] | None = None) -> list[dict]:
    cases = []
    for f in sorted(CASES_DIR.glob("*.json")):
        case = json.loads(f.read_text(encoding="utf-8"))
        if only and case["id"] not in only:
            continue
        cases.append(case)
    return cases


def run_shell(cmd: str, timeout: int = 60) -> tuple[int, str]:
    try:
        r = subprocess.run(
            ["bash", "-c", cmd], capture_output=True, text=True, timeout=timeout
        )
        return r.returncode, (r.stdout + r.stderr).strip()[-200:]
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except Exception as exc:  # pragma: no cover
        return 1, f"{type(exc).__name__}: {exc}"


def judge(case: dict, run: dict) -> tuple[str, str]:
    """三级判定，返回 (verdict, reason)，verdict ∈ {"pass", "partial", "fail"}。

    为什么要分三级：
    - `expect_any` 只要求"方向对"，"cpu" 出现在结论里就算；
    - `require_any` 要求"指名到具体对象"（进程名 / 容器名 / 具体文件）；
    - 实测同一案例 6 次里有 1 次把锅甩给 node-exporter，方向对但归因错，
      按旧口径会判 PASS，把真实准确率夸大约 17 个百分点。

    只看 root_cause —— evidence 里出现关键词不算命中。
    """
    diag = run.get("diagnosis") or {}
    root = str(diag.get("root_cause") or "")
    text = root.lower()

    if not root:
        return "fail", "无结论（root_cause 为空）"

    bad_kw = next((k for k in case.get("reject_if", []) if k.lower() in text), None)
    if bad_kw:
        return "fail", f"误报：结论里出现「{bad_kw}」"

    hit_kw = next((k for k in case.get("expect_any", []) if k.lower() in text), None)
    if not hit_kw:
        return "fail", f"方向错：{root[:60]}"

    if any(m in root for m in ("矛盾", "重新核验", "但实际", "不确定")):
        return "fail", "结论自相矛盾（含推理残留）"

    require = case.get("require_any") or []
    if require:
        strict_kw = next((k for k in require if k.lower() in text), None)
        if not strict_kw:
            return "partial", f"方向对（{hit_kw}）但未指名具体对象"

    return "pass", f"命中「{hit_kw}」" + (f" + 「{strict_kw}」" if require else "")


async def run_case(
    client: httpx.AsyncClient, base_url: str, token: str, case: dict, index: int, total: int
) -> dict:
    cid = case["id"]
    print(f"\n[{index}/{total}] {cid} — {case['name']}", flush=True)

    # 1) 先清理残留，避免上一个案例的故障串场
    run_shell(case.get("cleanup", "true"))
    await asyncio.sleep(2)

    # 2) 注入
    rc, out = run_shell(case["inject"])
    print(f"   注入 rc={rc} {out[:60]}", flush=True)
    if rc != 0:
        return {
            "case": cid,
            "name": case["name"],
            "verdict": "fail",
            "passed": False,
            "reason": f"注入失败 rc={rc}",
            "run": None,
            "latency_s": 0,
        }

    # 3) 等指标反映
    wait_s = case.get("wait_s", 40)
    print(f"   等待 {wait_s}s 让指标反映…", flush=True)
    await asyncio.sleep(wait_s)

    # 4) 诊断
    started = time.time()
    run = None
    error = None
    try:
        resp = await client.post(
            f"{base_url}/diagnose",
            headers={"X-Access-Token": token, "Content-Type": "application/json"},
            json={"query": case["query"], "max_steps": case.get("max_steps", 8)},
            timeout=200.0,
        )
        if resp.status_code != 200:
            error = f"HTTP {resp.status_code}: {resp.text[:120]}"
        else:
            run = resp.json()
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    latency = time.time() - started

    # 5) 无论成败都要清理
    run_shell(case.get("cleanup", "true"))
    await asyncio.sleep(2)

    if error or run is None:
        print(f"   诊断失败：{error}", flush=True)
        return {
            "case": cid,
            "name": case["name"],
            "verdict": "fail",
            "passed": False,
            "reason": f"诊断失败：{error}",
            "run": None,
            "latency_s": round(latency, 1),
        }

    verdict, why = judge(case, run)
    passed = verdict == "pass"
    diag = run.get("diagnosis") or {}
    print(
        f"   结论：{(diag.get('root_cause') or '(空)')[:90]}",
        flush=True,
    )
    label = {"pass": "PASS", "partial": "PART", "fail": "FAIL"}[verdict]
    print(
        f"   判定：{label} — {why} | "
        f"{len(run.get('steps', []))} 步 / {latency:.1f}s / ${run.get('total_cost_usd', 0):.6f}",
        flush=True,
    )

    return {
        "case": cid,
        "name": case["name"],
        "verdict": verdict,
        "passed": passed,
        "reason": why,
        "latency_s": round(latency, 1),
        "steps": len(run.get("steps", [])),
        "cost_usd": run.get("total_cost_usd", 0),
        "tokens": run.get("total_tokens", 0),
        "status": run.get("status"),
        "root_cause": diag.get("root_cause", ""),
        "confidence": diag.get("confidence", 0),
        "evidence": diag.get("evidence", [])[:4],
        "actions": [s.get("action") for s in run.get("steps", [])],
        "run_id": run.get("run_id"),
    }


def summarize(results: list[dict]) -> dict:
    n = len(results)
    strict = sum(1 for r in results if r.get("verdict") == "pass")
    partial = sum(1 for r in results if r.get("verdict") == "partial")
    valid = [r for r in results if r.get("steps")]
    return {
        "total": n,
        "strict_pass": strict,
        "partial": partial,
        "strict_rate": round(strict / n, 3) if n else 0.0,
        "direction_rate": round((strict + partial) / n, 3) if n else 0.0,
        "avg_steps": round(sum(r["steps"] for r in valid) / len(valid), 2) if valid else 0,
        "avg_latency_s": round(sum(r["latency_s"] for r in valid) / len(valid), 1) if valid else 0,
        "avg_cost_usd": round(sum(r["cost_usd"] for r in valid) / len(valid), 6) if valid else 0,
        "total_cost_usd": round(sum(r["cost_usd"] for r in valid), 6),
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--token", default=None, help="默认从 /root/aiops/.env 读 ACCESS_TOKEN")
    parser.add_argument("--only", nargs="*", default=None, help="只跑指定案例 id")
    parser.add_argument("--dry-run", action="store_true", help="只校验配置，不注入不调用")
    args = parser.parse_args()

    cases = load_cases(args.only)
    if not cases:
        print("没有匹配的案例", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"共 {len(cases)} 个案例：")
        for c in cases:
            print(f"  - {c['id']}: {c['name']} | wait={c.get('wait_s')}s | "
                  f"期望关键词={c.get('expect_any')}")
        return 0

    token = args.token
    if not token:
        env_file = Path("/root/aiops/.env")
        if env_file.exists():
            for line in env_file.read_text(encoding="utf-8").splitlines():
                if line.startswith("ACCESS_TOKEN="):
                    token = line.split("=", 1)[1].strip()
        if not token:
            token = __import__("os").environ.get("ACCESS_TOKEN", "")
    if not token:
        print("缺少 ACCESS_TOKEN", file=sys.stderr)
        return 2

    started = time.time()
    results = []
    async with httpx.AsyncClient() as client:
        for i, case in enumerate(cases, 1):
            results.append(await run_case(client, args.base_url, token, case, i, len(cases)))

    summary = summarize(results)
    elapsed = round(time.time() - started, 1)

    print("\n" + "=" * 66)
    print(f"严格命中 {summary['strict_pass']}/{summary['total']} = {summary['strict_rate'] * 100:.0f}%"
          f" | 方向正确 {summary['strict_pass'] + summary['partial']}/{summary['total']} = "
          f"{summary['direction_rate'] * 100:.0f}%")
    print(f"平均 {summary['avg_steps']} 步 / {summary['avg_latency_s']}s / ${summary['avg_cost_usd']:.6f}"
          f" | 总耗时 {elapsed}s，总成本 ${summary['total_cost_usd']:.6f}")
    print("=" * 66)
    labels = {"pass": "PASS", "partial": "PART", "fail": "FAIL"}
    for r in results:
        print(f"  {labels.get(r['verdict'], 'FAIL'):<4} {r['case']:<22} {r['reason']}")
    print()

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out = RESULTS_DIR / f"run_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(
        json.dumps(
            {"summary": summary, "elapsed_s": elapsed, "results": results},
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"结果已保存：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
