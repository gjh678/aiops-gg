# -*- coding: utf-8 -*-
"""告警接收与推送。

链路：Prometheus 规则 → Alertmanager → `POST /api/alerts/webhook` → 落盘 + 飞书群。

设计取舍：
- 推送**不经过 agent**（7×24 的管道不该烧 token）；agent 只在人点「诊断」时才醒。
- 飞书 webhook 从环境变量 ``FEISHU_WEBHOOK`` 读；未配置则只落盘不推送。
"""

from __future__ import annotations

import json
import os
import urllib.request
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
ALERT_DIR = ROOT / "ops" / "alerts"
ALERT_FILE = ALERT_DIR / "alerts.jsonl"


def normalize(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """把 Alertmanager 的 webhook 载荷压成扁平告警列表。"""
    out: list[dict[str, Any]] = []
    for a in payload.get("alerts", []) or []:
        labels = a.get("labels") or {}
        ann = a.get("annotations") or {}
        out.append({
            "id": uuid.uuid4().hex[:10],
            "received_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": a.get("status", "firing"),
            "alertname": labels.get("alertname", "unknown"),
            "severity": labels.get("severity", "warning"),
            "instance": labels.get("instance", ""),
            "service": labels.get("service", ""),
            "summary": ann.get("summary", ""),
            "description": ann.get("description", ""),
            "starts_at": a.get("startsAt", ""),
            "fingerprint": a.get("fingerprint", ""),
            "source": payload.get("receiver", "alertmanager"),
            "data_class": payload.get("data_class", "unverified_webhook"),
        })
    return out


def save(items: list[dict[str, Any]]) -> None:
    ALERT_DIR.mkdir(parents=True, exist_ok=True)
    with ALERT_FILE.open("a", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")


def recent(limit: int = 50) -> list[dict[str, Any]]:
    if not ALERT_FILE.is_file():
        return []
    lines = ALERT_FILE.read_text(encoding="utf-8").splitlines()[-limit:]
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(out))


def push_feishu(text: str) -> dict[str, Any]:
    """推送到飞书群机器人。未配置 webhook 时返回 skipped。"""
    url = os.environ.get("FEISHU_WEBHOOK", "").strip()
    if not url:
        return {"ok": False, "skipped": True, "reason": "未配置 FEISHU_WEBHOOK"}
    body = json.dumps({"msg_type": "text", "content": {"text": text}}).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode())
            return {"ok": data.get("code", data.get("StatusCode", -1)) == 0, "status": r.status}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


def format_alert_text(a: dict[str, Any]) -> str:
    icon = "🔴" if a.get("severity") == "critical" else "🟠"
    lines = [
        f"{icon} {a.get('alertname')} · {a.get('severity')}",
        f"实例：{a.get('instance') or '-'}",
        f"摘要：{a.get('summary') or '-'}",
    ]
    if a.get("description"):
        lines.append(f"详情：{a['description']}")
    lines.append(f"时间：{a.get('received_at')}")
    return "\n".join(lines)
