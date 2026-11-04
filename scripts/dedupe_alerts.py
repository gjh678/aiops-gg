# -*- coding: utf-8 -*-
"""把历史重复告警按 fingerprint 合并（保留最新一条，累计 repeats）。

用法（仓库根目录）：
    python scripts/dedupe_alerts.py           # 预览
    python scripts/dedupe_alerts.py --apply   # 落盘
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALERT_FILE = ROOT / "ops" / "alerts" / "alerts.jsonl"
LIVE = {"open", "investigating"}


def main() -> None:
    apply = "--apply" in sys.argv
    if not ALERT_FILE.is_file():
        print("没有告警文件")
        return
    rows = [json.loads(x) for x in ALERT_FILE.read_text(encoding="utf-8").splitlines() if x.strip()]

    # 只合并「未结束」的重复；已结束的记录是历史，保留
    keep: dict[str, dict] = {}
    out: list[dict] = []
    merged = 0
    for a in rows:
        fp = a.get("fingerprint") or ""
        st = a.get("state") or "open"
        if fp and st in LIVE and fp in keep:
            base = keep[fp]
            base["repeats"] = int(base.get("repeats") or 1) + int(a.get("repeats") or 1)
            base["last_seen"] = max(base.get("last_seen") or "", a.get("received_at") or "")
            merged += 1
            continue
        if fp and st in LIVE:
            keep[fp] = a
        out.append(a)

    print(f"原始 {len(rows)} 条，合并 {merged} 条，保留 {len(out)} 条")
    for a in out:
        if (a.get("state") or "open") in LIVE:
            print(f"  未结束：{a.get('alertname')} | {a.get('instance')} | repeats={a.get('repeats')}")

    if apply and merged:
        tmp = ALERT_FILE.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in out) + "\n", encoding="utf-8")
        tmp.replace(ALERT_FILE)
        print("已写回", ALERT_FILE)
    elif not apply:
        print("（预览模式，加 --apply 落盘）")


if __name__ == "__main__":
    main()
