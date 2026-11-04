#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""汇总可用于论文的实验数据。"""
import collections
import glob
import json
import statistics as st
from datetime import datetime

print("=== 离线 harness 全部运行汇总 ===")
agg = collections.defaultdict(lambda: {"n": 0, "pass": 0, "steps": [], "lat": [], "cost": []})
runs = 0
for f in glob.glob("/root/aiops/eval/results/run_*.json"):
    d = json.load(open(f))
    runs += 1
    for r in d.get("results", []):
        a = agg[r["case"]]
        a["n"] += 1
        a["pass"] += 1 if r.get("passed") else 0
        a["steps"].append(r.get("steps", 0))
        a["lat"].append(r.get("latency_s", 0))
        a["cost"].append(r.get("cost_usd", 0))

print("运行批次数", runs, "涉及用例", len(agg))
for k, v in sorted(agg.items()):
    print("  %-26s n=%2d 通过=%d/%d 步数均值=%.1f 延迟=%.1fs 成本=$%.4f" % (
        k, v["n"], v["pass"], v["n"],
        st.mean(v["steps"]), st.mean(v["lat"]), st.mean(v["cost"])))

print()
print("=== 工单真实表现（tickets）===")
rows = []
for f in glob.glob("/root/aiops/tickets/*/case.json"):
    c = json.load(open(f))
    ts = [t.get("at") for t in c.get("transitions", []) if t.get("at")]
    dur = None
    if len(ts) >= 2:
        try:
            a = datetime.fromisoformat(ts[0])
            b = datetime.fromisoformat(ts[-1])
            dur = (b - a).total_seconds()
        except Exception:
            pass
    rows.append((c.get("case_id"), c.get("status"), dur,
                 len(c.get("transitions") or []), c.get("priority")))

print("总数", len(rows))
st_ok = [r for r in rows if r[2] is not None]
if st_ok:
    print("有完整起止时间", len(st_ok), "中位耗时 %.0fs" % st.median([r[2] for r in st_ok]))
print("按优先级", dict(collections.Counter(r[4] for r in rows)))
print("状态", dict(collections.Counter(r[1] for r in rows)))

print()
print("=== 告警总量 ===")
n = 0
for line in open("/root/aiops/ops/alerts/alerts.jsonl", encoding="utf-8"):
    if line.strip():
        n += 1
print("告警记录行数", n)

print()
print("=== 知识库规模 ===")
kb = 0
for line in open("/root/aiops/artifacts/embed_cache.json", encoding="utf-8"):
    try:
        d = json.loads(line)
        kb = len(d) if isinstance(d, (list, dict)) else kb
    except Exception:
        pass
print("embed_cache 条目", kb)
