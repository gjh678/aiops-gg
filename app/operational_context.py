"""给系统助手提供告警与工单的只读上下文。

不依赖网页 API，直接读取与工作台同一份落盘数据：
- `ops/alerts/alerts.jsonl`
- `tickets/<case_id>/case.json`

只读、限量、按问题聚焦；不写文件、不执行状态迁移。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from app import alerts as alert_store
from app.config import get_settings
from team.store import TicketStore


@dataclass(frozen=True)
class OperationalCitation:
    source: str
    section: str
    text: str


@dataclass(frozen=True)
class OperationalContext:
    text: str
    citations: tuple[OperationalCitation, ...]


_CASE_ID = re.compile(r"\bC\d{8}-\d{6}-[A-Za-z0-9]{4,}\b")
_ALERT_ID = re.compile(r"\b[0-9a-f]{10}\b")


def _short(value: Any, limit: int = 360) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit] + ("…" if len(text) > limit else "")


def _format_alert(item: dict[str, Any]) -> str:
    return (
        f"id={item.get('id') or '?'} | alertname={item.get('alertname') or '?'} | "
        f"severity={item.get('severity') or '?'} | state={item.get('state') or item.get('status') or '?'} | "
        f"instance={item.get('instance') or '-'} | service={item.get('service') or '-'} | "
        f"received_at={item.get('received_at') or '?'} | case_id={item.get('case_id') or '-'}\n"
        f"summary={_short(item.get('summary'), 500)}\n"
        f"description={_short(item.get('description'), 500)}"
    )


def _ticket_summary(item: dict[str, Any]) -> str:
    return (
        f"case_id={item.get('case_id') or '?'} | status={item.get('status') or '?'} | "
        f"alert_id={item.get('alert_id') or '-'} | updated_at={item.get('updated_at') or '?'}\n"
        f"alert={_short(item.get('alert'), 400)}"
    )


def _ticket_detail(case: Any) -> str:
    """只展开诊断/处置/审批/验证/复盘的关键字段，不把整份轨迹塞进上下文。"""
    data = case.to_dict()
    diagnosis = data.get("diagnosis") or {}
    remediation = data.get("remediation") or {}
    approval = data.get("approval") or {}
    verification = data.get("verification") or {}
    closure = data.get("closure") or {}
    parts = [
        f"case_id={data.get('case_id')} | status={data.get('status')} | alert_id={data.get('alert_id') or '-'}",
        f"alert={_short(data.get('alert'), 500)}",
        f"created_at={data.get('created_at') or '?'} | updated_at={data.get('updated_at') or '?'}",
        f"priority={data.get('priority') or '-'} | affected_services={', '.join(data.get('affected_services') or []) or '-'}",
        "diagnosis=" + _short(json.dumps(diagnosis, ensure_ascii=False, default=str), 1800),
        "remediation=" + _short(json.dumps(remediation, ensure_ascii=False, default=str), 1200),
        "approval=" + _short(json.dumps(approval, ensure_ascii=False, default=str), 800),
        "verification=" + _short(json.dumps(verification, ensure_ascii=False, default=str), 800),
        "closure=" + _short(json.dumps(closure, ensure_ascii=False, default=str), 1200),
    ]
    roles = data.get("role_runs") or []
    if roles:
        parts.append(
            "role_runs="
            + "；".join(
                f"{r.get('role')}: {'ok' if r.get('ok') else 'failed'} / {_short(r.get('summary'), 220)}"
                for r in roles[:6]
            )
        )
    return "\n".join(parts)


def _find_case(question: str, tickets: list[dict[str, Any]]) -> str | None:
    for case_id in _CASE_ID.findall(question or ""):
        if any(item.get("case_id") == case_id for item in tickets):
            return case_id
        # 即使不在最近列表里，也尝试从磁盘读取，支持旧工单编号
        return case_id
    return None


def _find_alert(question: str, recent: list[dict[str, Any]]) -> dict[str, Any] | None:
    wanted = set(_ALERT_ID.findall(question or ""))
    if wanted:
        for item in recent:
            if item.get("id") in wanted:
                return item
        for item in alert_store.load_all():
            if item.get("id") in wanted:
                return item
    return None


def build_operational_context(question: str) -> OperationalContext:
    """生成告警/工单快照；无数据时明确返回“没有记录”，不伪造。"""
    store = TicketStore(get_settings().tickets_dir)
    recent_alerts = alert_store.recent(8)
    recent_tickets = store.list_recent(8)
    citations: list[OperationalCitation] = []
    lines: list[str] = []

    if recent_alerts:
        lines.append("【最近告警】按接收时间倒序，最多 8 条：")
        lines.extend(f"- {_format_alert(item)}" for item in recent_alerts)
        citations.append(
            OperationalCitation(
                source="ops/alerts/alerts.jsonl",
                section="最近告警",
                text="\n\n".join(_format_alert(item) for item in recent_alerts),
            )
        )
    else:
        lines.append("【最近告警】当前没有落盘告警记录。")

    if recent_tickets:
        lines.append("【最近工单】按更新时间倒序，最多 8 条：")
        lines.extend(f"- {_ticket_summary(item)}" for item in recent_tickets)
        citations.append(
            OperationalCitation(
                source="tickets/*/case.json",
                section="最近工单",
                text="\n\n".join(_ticket_summary(item) for item in recent_tickets),
            )
        )
    else:
        lines.append("【最近工单】当前没有落盘工单记录。")

    case_id = _find_case(question, recent_tickets)
    if case_id:
        case = store.load(case_id)
        if case is not None:
            detail = _ticket_detail(case)
            lines.append(f"【指定工单详情】{case_id}\n{detail}")
            citations.append(
                OperationalCitation(
                    source=f"tickets/{case_id}/case.json",
                    section="指定工单详情",
                    text=detail,
                )
            )
        else:
            lines.append(f"【指定工单】未找到 {case_id}。")

    alert = _find_alert(question, recent_alerts)
    if alert is not None:
        detail = _format_alert(alert)
        lines.append(f"【指定告警详情】{alert.get('id')}\n{detail}")
        citations.append(
            OperationalCitation(
                source="ops/alerts/alerts.jsonl",
                section=f"告警 {alert.get('id')}",
                text=detail,
            )
        )

    return OperationalContext(text="\n".join(lines), citations=tuple(citations))
