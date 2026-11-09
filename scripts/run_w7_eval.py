# -*- coding: utf-8 -*-
"""W7 评测运行器：逐 case 调 /api/team/run，记录根因命中、耗时、成本。

用法：
  BASE_URL=http://192.168.1.4:8000 ACCESS_TOKEN=... \
    python scripts/run_w7_eval.py --limit 2 --budget-usd 0.2
"""
from __future__ import annotations

import argparse
import json
import os
import time
import urllib.request
from datetime import datetime
from pathlib import Path


def post(url: str, token: str, payload: dict, timeout: int = 300) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "X-Access-Token": token},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default="eval/w7/cases.json")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--budget-usd", type=float, default=0.2)
    ap.add_argument("--out", default="eval/w7")
    args = ap.parse_args()

    base = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
    token = os.environ.get("ACCESS_TOKEN", "")
    cases = json.loads(Path(args.cases).read_text(encoding="utf-8"))["cases"]
    if args.limit:
        cases = cases[: args.limit]

    rows, spent = [], 0.0
    for c in cases:
        if spent >= args.budget_usd:
            rows.append({"id": c["id"], "skipped": "budget"})
            continue
        started = time.time()
        try:
            d = post(f"{base}/api/team/run", token, {"query": c["query"]})
            root = str((d.get("diagnosis") or {}).get("root_cause") or "")
            conf = (d.get("diagnosis") or {}).get("confidence")
            cost = sum(float(r.get("cost_usd") or 0) for r in d.get("role_runs") or [])
            hit = any(k.lower() in root.lower() for k in c["expect"]) or \
                  any(k.lower() in json.dumps(d.get("diagnosis") or {}, ensure_ascii=False).lower() for k in c["expect"])
            rows.append({"id": c["id"], "layer": c["layer"], "case_id": d.get("case_id"),
                         "status": d.get("status"), "root_cause": root[:120], "confidence": conf,
                         "hit": bool(hit), "cost_usd": round(cost, 6),
                         "elapsed_s": round(time.time() - started, 1)})
            spent += cost
        except Exception as exc:  # noqa: BLE001
            rows.append({"id": c["id"], "error": f"{type(exc).__name__}: {exc}"})

    total = [r for r in rows if "cost_usd" in r]
    summary = {
        "ran": len(total), "skipped": len(rows) - len(total),
        "hit": sum(1 for r in total if r.get("hit")),
        "hit_rate": round(sum(1 for r in total if r.get("hit")) / len(total), 3) if total else 0,
        "cost_usd": round(spent, 6),
        "avg_elapsed_s": round(sum(r["elapsed_s"] for r in total) / len(total), 1) if total else 0,
    }
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    payload = {"at": stamp, "base": base, "summary": summary, "rows": rows}
    (out_dir / f"report-{stamp}.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    md = [f"# W7 评测 {stamp}", "", f"- 运行：{summary['ran']} / 跳过：{summary['skipped']}",
          f"- 根因命中：{summary['hit']}/{summary['ran']}（{summary['hit_rate']:.0%}）",
          f"- 成本：${summary['cost_usd']}｜平均耗时：{summary['avg_elapsed_s']}s", "", "| case | 层级 | 结果 | 根因 | 置信度 | 成本 |", "|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['id']} | {r.get('layer','-')} | {'✅' if r.get('hit') else r.get('error','—')} | {r.get('root_cause','-')} | {r.get('confidence','-')} | {r.get('cost_usd','-')} |")
    (out_dir / f"report-{stamp}.md").write_text("\n".join(md), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
