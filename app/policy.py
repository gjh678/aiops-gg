# -*- coding: utf-8 -*-
"""W2 · 自动开案策略。

默认保守，宁可漏开也不乱烧钱：

1. 只处理 `firing`（resolved 走告警回收，不建事件）；
2. 只处理 `critical`（可用配置放宽）；
3. 持续时间不足 `min_age_s` 的抖动不接；
4. **没有 `asset_id` 标签的一律不接**——多主机场景下无法定位影响面，
   这正是方案里「缺标签目标进入治理列表」的那条；
5. 同 fingerprint 已有 queued/running 事件时只合并（由 EventStore 保证幂等）。

策略只做「该不该开」，不做模型判断；判定依据全部可回读。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.config import get_settings

SEVERITY_RANK = {"info": 1, "warning": 2, "critical": 3}


def _parse_ts(value: str) -> datetime | None:
    if not value:
        return None
    v = value.strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def decide(
    alert: dict[str, Any],
    *,
    min_severity: str = "critical",
    min_age_s: int = 60,
    now: datetime | None = None,
    skip_services: str | None = None,
) -> dict[str, Any]:
    """返回 {action: enqueue|skip, reason, priority}。"""
    now = now or datetime.now(timezone.utc)

    status = str(alert.get("status") or alert.get("state") or "firing").lower()
    if status not in ("firing", "open"):
        return {"action": "skip", "reason": f"非 firing（{status}）", "priority": "P3"}

    severity = str(alert.get("severity") or (alert.get("labels") or {}).get("severity") or "").lower()
    need = SEVERITY_RANK.get(min_severity.lower(), 3)
    if SEVERITY_RANK.get(severity, 0) < need:
        return {"action": "skip", "reason": f"severity={severity or '未知'} 低于自动开案门槛 {min_severity}",
                "priority": "P3"}

    labels = alert.get("labels") or {}
    allowlist = {
        item.strip()
        for item in str(get_settings().autodiagnose_alert_allowlist or "").split(",")
        if item.strip()
    }
    if allowlist:
        name = str(alert.get("alertname") or labels.get("alertname") or "").strip()
        if name not in allowlist:
            return {
                "action": "skip",
                "reason": f"alertname={name or '未知'} 不在自动开案白名单（{','.join(sorted(allowlist))}）",
                "priority": "P3",
            }
    asset_id = str(labels.get("asset_id") or alert.get("asset_id") or "").strip()
    if not asset_id:
        return {"action": "skip", "reason": "缺少 asset_id 标签，无法定位资产（进入标签治理）", "priority": "P2"}

    service = str(labels.get("service") or alert.get("service") or "").strip()
    raw_skip = (
        skip_services
        if skip_services is not None
        else get_settings().autodiagnose_skip_services
    )
    skip = {s.strip() for s in raw_skip.split(",") if s.strip()}
    if service and service in skip:
        return {
            "action": "skip",
            "reason": f"service={service} 在自动开案跳过列表（常驻演示靶子）",
            "priority": "P2",
        }

    started = _parse_ts(str(alert.get("starts_at") or alert.get("startsAt") or ""))
    if started is not None:
        age = (now - started).total_seconds()
        if age < min_age_s:
            return {"action": "skip", "reason": f"持续时间 {int(age)}s < {min_age_s}s，先观察", "priority": "P2"}

    priority = "P1" if severity == "critical" else "P2"
    return {"action": "enqueue", "reason": "符合自动开案策略", "priority": priority}


def explain(alert: dict[str, Any], decision: dict[str, Any]) -> str:
    """给审计/页面用的一行说明。"""
    name = alert.get("alertname") or "?"
    asset = (alert.get("labels") or {}).get("asset_id") or "-"
    return f"{name}@{asset} → {decision['action']}（{decision['reason']}）"
