# -*- coding: utf-8 -*-
"""把历史告警与工单对齐：已关单的告警标 resolved，有在途工单的标 investigating。

用法（仓库根目录）：
    python scripts/migrate_alert_state.py            # 只看不改
    python scripts/migrate_alert_state.py --apply    # 落盘
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALERT_FILE = ROOT / "ops" / "alerts" / "alerts.jsonl"
TICKETS = ROOT / "tickets" if (ROOT / "tickets").is_dir() else ROOT / "ops" / "tickets"


def load_alerts() -> list[dict]:
    if not ALERT_FILE.is_file():
        return []
    out = []
    for line in ALERT_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def load_cases() -> list[dict]:
    out = []
    for path in TICKETS.glob("*/case.json"):
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            continue
    return out


def main() -> None:
    apply = "--apply" in sys.argv
    alerts = load_alerts()
    cases = load_cases()

    by_alert: dict[str, dict] = {}
    for c in cases:
        aid = c.get("alert_id") or ""
        if aid:
            by_alert[aid] = c

    changed = []
    for a in alerts:
        st = a.get("state")
        case = by_alert.get(a.get("id") or "")
        if case:
            a["case_id"] = case["case_id"]
            if case.get("status") == "closed":
                if st != "resolved":
                    a["state"] = "resolved"
                    a["resolved_at"] = case.get("updated_at") or a.get("received_at")
                    a["resolved_by"] = "历史对齐"
                    a["resolution"] = "关联工单已关单（迁移脚本回填）"
                    changed.append(a["id"])
            elif st != "investigating":
                a["state"] = "investigating"
                changed.append(a["id"])
        elif not st:
            a["state"] = "resolved" if a.get("status") == "resolved" else "open"

    print(f"告警 {len(alerts)} 条，工单 {len(cases)} 张，关联 {len(by_alert)} 个，需更新 {len(changed)} 条")
    for a in alerts:
        print(f"  {a.get('id')} | {a.get('state')} | {a.get('alertname')} | case={a.get('case_id') or '-'}")

    if apply and changed:
        tmp = ALERT_FILE.with_suffix(".jsonl.tmp")
        tmp.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in alerts) + "\n", encoding="utf-8")
        tmp.replace(ALERT_FILE)
        print("已写回", ALERT_FILE)
    elif not apply:
        print("（预览模式，加 --apply 落盘）")


if __name__ == "__main__":
    main()
