#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""批量跑一批告警的完整闭环，逐条落盘，最后出汇总。

用法：
    batch.py low     # 10 条 warning
    batch.py high    # 10 条 critical
    batch.py <fault> <fault> ...
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_case  # noqa: E402

LOW = ["cpu_high", "mem_high", "disk_high", "load_high", "swap_high",
       "io_high", "ctx_switch", "disk_util", "scrape_slow", "oom_kill"]
HIGH = ["instance_down", "node_exporter_down", "disk_crit", "cpu_crit", "mem_crit",
        "load_crit", "swap_crit", "fs_readonly", "prom_reload_fail", "scrape_timeout"]


def main() -> None:
    arg = sys.argv[1] if len(sys.argv) > 1 else "low"
    faults = LOW if arg == "low" else HIGH if arg == "high" else sys.argv[1:]
    tag = arg if arg in ("low", "high") else "custom"
    out = (Path(os.environ.get("DRILL_HOME", "/root/drill")) / "results"
           / f"batch-{tag}-{datetime.now().strftime('%H%M')}.json")
    results = []
    for i, f in enumerate(faults, 1):
        print(f"\n########## [{i}/{len(faults)}] {f} ##########", flush=True)
        try:
            rec = run_case.run(f, "will.gao", keep=False, wait_fire=260)
        except Exception as exc:  # noqa: BLE001
            rec = {"fault": f, "result": "driver_crash",
                   "error": f"{type(exc).__name__}: {exc}"}
            print(f"  驱动异常：{rec['error']}", flush=True)
        results.append(rec)
        out.write_text(json.dumps(results, ensure_ascii=False, indent=2))
        # 每条之间留一分钟让指标回落，避免上一条的余波污染下一条
        time.sleep(45)

    print("\n\n================ 汇总 ================", flush=True)
    for r in results:
        print(f"{r.get('fault'):20} {r.get('alert'):26} {r.get('result'):22} "
              f"case={r.get('case_id')} final={r.get('final_status')}", flush=True)
    print(f"\n明细：{out}", flush=True)


if __name__ == "__main__":
    main()
