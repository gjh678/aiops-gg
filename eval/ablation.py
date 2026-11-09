"""单岗 vs 三岗 消融实验。

同一组告警，分别跑 POST /diagnose 和 POST /api/team/run，
对比每一步的指标。这是答辩那张"多花多少钱、多准多少"表的数据来源。

用法：
    python eval/ablation.py                         # 远程服务器（默认）
    AIOPS_BASE=http://127.0.0.1:8011 python eval/ablation.py    # 本地
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import httpx

TOKEN = os.environ.get("AIOPS_TOKEN", "")
if not TOKEN:
    raise SystemExit("缺少 AIOPS_TOKEN 环境变量（不要把令牌写进代码）")
BASE = os.environ.get("AIOPS_BASE", "http://47.99.2.222:8000")
HEADERS = {"X-Access-Token": TOKEN, "Content-Type": "application/json"}
OUT = Path("eval") / f"ablation-results-{time.strftime('%Y%m%d-%H%M')}.json"
REPORT = OUT.with_suffix(".md")

QUERIES = [
    ("cpu-high", "主机 CPU 使用率突然飙到 90%，持续了 5 分钟，请诊断原因"),
    ("disk-growing", "磁盘使用率以每小时 2% 的速度上涨，/var/log 目录异常大且无法删除"),
    ("target-down", "监控告警：Prometheus 抓取目标 down，是采集断了还是服务挂了"),
    ("container-restart", "容器服务反复重启，日志显示 exited with code 137"),
    ("memory-pressure", "主机内存使用率接近 90%，不确定是进程泄漏还是页缓存，请诊断"),
]


async def single_diagnose(client: httpx.AsyncClient, query: str) -> dict:
    t0 = time.perf_counter()
    resp = await client.post(
        f"{BASE}/diagnose", json={"query": query, "max_steps": 10}, timeout=180,
    )
    data = resp.json()
    steps = data.get("steps", [])
    tools = sorted({s.get("action", "") for s in steps if s.get("action")})
    diag = data.get("diagnosis") or {}
    return {
        "elapsed_ms": (time.perf_counter() - t0) * 1000,
        "http_status": resp.status_code,
        "status": data.get("status", ""),
        "model": data.get("model", ""),
        "steps": len(steps),
        "tools_used": tools,
        "tools_count": len(tools),
        "cost_usd": data.get("total_cost_usd", 0),
        "tokens": data.get("total_tokens", 0),
        "root_cause": diag.get("root_cause", "")[:120],
        "confidence": diag.get("confidence", 0),
        "risk": diag.get("risk", ""),
        "evidence": len(diag.get("evidence") or []),
        "error": "",
    }


async def team_diagnose(client: httpx.AsyncClient, query: str) -> dict:
    t0 = time.perf_counter()
    resp = await client.post(
        f"{BASE}/api/team/run", json={"query": query}, timeout=300,
    )
    data = resp.json()
    runs = data.get("role_runs", [])
    diag_run = next((r for r in runs if r.get("role") == "diagnosis"), {})
    diag_payload = diag_run.get("payload") or {}
    return {
        "elapsed_ms": (time.perf_counter() - t0) * 1000,
        "http_status": resp.status_code,
        "status": data.get("status", ""),
        "model": "",
        "role_runs": len(runs),
        "tools_used": [],  # 三岗只诊断岗有工具，且不直接统计
        "tools_count": 0,
        "cost_usd": sum(r.get("cost_usd", 0) for r in runs),
        "tokens": sum(r.get("tokens", 0) for r in runs),
        "root_cause": diag_payload.get("root_cause", "")[:120],
        "confidence": diag_payload.get("confidence", 0),
        "risk": "",
        "evidence": len(diag_payload.get("evidence") or []),
        "priority": data.get("priority", ""),
        "affected_services": data.get("affected_services", []),
        "stop_reason": data.get("stop_reason", ""),
        "error": "",
    }


def diff(single: dict, team: dict) -> str:
    """一句话总结差异。"""
    parts = []
    if team["cost_usd"] > 0 and single["cost_usd"] > 0:
        ratio = team["cost_usd"] / single["cost_usd"]
        parts.append(f"成本 {ratio:.1f}×")
    if single["steps"]:
        parts.append(f"步数 {team.get('role_runs', 0)}岗 vs {single['steps']}步")
    if single["evidence"] or team.get("evidence", 0):
        parts.append(f"证据 {single['evidence']}→{team.get('evidence', 0)}")
    return "，".join(parts) if parts else "—"


def render_report(results: list[dict]) -> str:
    lines = [
        "# AIOps 消融实验：单 Agent vs 三岗协同",
        f"",
        f"**实验时间**：{time.strftime('%Y-%m-%d %H:%M')}",
        f"**服务器**：{BASE}",
        f"**告警数**：{len(results)} 条",
        f"**实验法**：同一条告警先后跑单岗和三岗，各一次；不算多轮，只比首次运行。",
        f"",
        f"## 指标对比",
        f"",
        f"| # | 场景 | 单岗耗时 | 三岗耗时 | 单岗成本 | 三岗成本 | 单岗步数 | 三岗岗数 | 单岗证据 | 三岗证据 | 差异",
        f"|----|------|------|------|------|------|------|------|------|------|------",
    ]
    for i, r in enumerate(results, 1):
        q = r["query"]
        s = r.get("single", {})
        t = r.get("team", {})
        if s.get("error"): s = {}
        if t.get("error"): t = {}
        lines.append(
            f"| {i} | {q} "
            f"| {s.get('elapsed_ms', 0)/1000:.1f}s "
            f"| {t.get('elapsed_ms', 0)/1000:.1f}s "
            f"| ${s.get('cost_usd', 0):.4f} "
            f"| ${t.get('cost_usd', 0):.4f} "
            f"| {s.get('steps', 0)} "
            f"| {t.get('role_runs', 0)} "
            f"| {s.get('evidence', 0)} "
            f"| {t.get('evidence', 0)} "
            f"| {diff(s, t)} |"
        )

    total_s = sum(r.get("single", {}).get("cost_usd", 0) or 0 for r in results)
    total_t = sum(r.get("team", {}).get("cost_usd", 0) or 0 for r in results)
    lines.append(f"")
    lines.append(f"## 汇总")
    lines.append(f"")
    lines.append(f"- 单岗总成本：${total_s:.4f}")
    lines.append(f"- 三岗总成本：${total_t:.4f}")
    lines.append(f"- 成本比：{total_t/total_s:.1f}×" if total_s > 0 else "- 成本比：N/A")

    lines.append(f"")
    lines.append(f"## 典型差异")
    lines.append(f"")
    for r in results:
        q = r["query"]
        s = r.get("single", {})
        t = r.get("team", {})
        sr = s.get("root_cause", ""); tr = t.get("root_cause", "")
        if sr and tr and sr != tr:
            lines.append(f"- **{q}**：单岗判断「{sr[:60]}」，三岗判断「{tr[:60]}」")
        if t.get("status") != s.get("status", ""):
            lines.append(f"- **{q}**：单岗状态 {s.get('status')}，三岗状态 {t.get('status')}")

    return "\n".join(lines)


async def main():
    OUT.parent.mkdir(parents=True, exist_ok=True)
    print(f"消融实验：{BASE}")
    print(f"告警数：{len(QUERIES)}，预计 8–15 分钟")
    print()

    results = []
    async with httpx.AsyncClient(verify=False) as client:
        for tag, query in QUERIES:
            print(f"\n{'─'*70}\n{tag}: {query}\n{'─'*70}")

            s_result = {}
            try:
                s_result = await single_diagnose(client, query)
                print(f"  单岗 │ {s_result['status']:12} {s_result['steps']}步 {s_result['tools_count']}工具 ${s_result['cost_usd']:.4f} {s_result['elapsed_ms']/1000:.1f}s │ {s_result['root_cause'][:60]}")
            except Exception as e:
                s_result = {"error": str(e)}
                print(f"  单岗 ERR: {e}")

            await asyncio.sleep(4)

            t_result = {}
            try:
                t_result = await team_diagnose(client, query)
                print(f"  三岗 │ {t_result['status']:12} {t_result['role_runs']}岗 ${t_result['cost_usd']:.4f} {t_result['elapsed_ms']/1000:.1f}s │ 优先 {t_result.get('priority','?')} 根因 {t_result['root_cause'][:50]}")
            except Exception as e:
                t_result = {"error": str(e)}
                print(f"  三岗 ERR: {e}")

            results.append({"tag": tag, "query": query, "single": s_result, "team": t_result})
            await asyncio.sleep(6)

    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    REPORT.write_text(render_report(results), encoding="utf-8")
    print(f"\n{'='*70}")
    print(f"结果已写入 {OUT}")
    print(f"报告已写入 {REPORT}")
    print(f"\"\"\"{REPORT.read_text(encoding='utf-8')[:800]}\"\"\"...")


if __name__ == "__main__":
    asyncio.run(main())
