# -*- coding: utf-8 -*-
"""P1 · 工单草稿。

只生成草稿，不调用外部工单系统，不自动执行。目的是把告警、证据和处置建议
收敛成可人工确认的结构化记录，避免“微信/电话口头交接”。

字段边界：
- observed_symptoms：已有观测
- root_cause_hypothesis：只能是假设
- open_questions：证据不足时必须明确写待确认
- proposed_actions：建议动作，不代表已执行
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Any

MAX_TEXT = 500
MAX_EVIDENCE = 20


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    if value is None:
        return ""
    return str(value).strip()[:limit]


def _evidence_ids(evidence: list[dict[str, Any]]) -> list[str]:
    ids: list[str] = []
    for item in evidence[:MAX_EVIDENCE]:
        eid = _text(item.get("evidence_id") or item.get("id"), 120)
        if eid and eid not in ids:
            ids.append(eid)
    return ids


def build_ticket_draft(
    *,
    alert: dict[str, Any],
    diagnosis: dict[str, Any] | None = None,
    evidence: list[dict[str, Any]] | None = None,
    remediation: dict[str, Any] | None = None,
    execution_source: str = "unknown",
) -> dict[str, Any]:
    """把告警上下文整理成工单草稿；不判断恢复，也不关单。"""
    diag = diagnosis or {}
    ev = evidence or []
    rem = remediation or {}
    alertname = _text(alert.get("alertname") or alert.get("name"), 120) or "未命名告警"
    instance = _text(alert.get("instance"), 180) or "未知实例"
    severity = _text(alert.get("severity"), 40) or "unknown"
    summary = _text(alert.get("summary") or alert.get("description"), 1000)

    observed = diag.get("observed_symptoms") or diag.get("findings") or []
    if isinstance(observed, str):
        observed = [observed]
    hypothesis = _text(
        diag.get("root_cause_hypothesis") or diag.get("root_cause") or "",
        1000,
    )
    open_questions = diag.get("open_questions") or diag.get("uncertainties") or []
    if isinstance(open_questions, str):
        open_questions = [open_questions]

    steps = rem.get("steps") or []
    proposed_actions: list[dict[str, str]] = []
    for step in steps[:10]:
        if not isinstance(step, dict):
            continue
        proposed_actions.append({
            "id": _text(step.get("id") or f"S{len(proposed_actions) + 1}", 20),
            "action": _text(step.get("action") or step.get("title"), 200),
            "command": _text(step.get("command"), 300),
        })

    ids = _evidence_ids(ev)
    evidence_status = "ok" if ids else "missing"
    pending = [_text(x, 300) for x in open_questions if _text(x, 300)]
    if not ids and not pending:
        pending.append("缺少可引用的证据，需人工确认后再决定是否处置")

    if hypothesis and not ids:
        hypothesis = "假设：%s（尚缺可引用证据，不能当作已确认根因）" % hypothesis

    draft_id = "draft-" + hashlib.sha256(
        f"{alertname}|{instance}|{summary}|{execution_source}".encode("utf-8")
    ).hexdigest()[:12]
    title = f"[{severity}] {alertname} · {instance}"
    approval_required = bool(proposed_actions)
    draft = {
        "draft_id": draft_id,
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "title": title[:200],
        "priority": severity,
        "affected_asset": instance,
        "summary": summary,
        "observed_symptoms": [_text(x) for x in observed if _text(x)],
        "root_cause_hypothesis": hypothesis,
        "open_questions": pending,
        "evidence_ids": ids,
        "evidence_status": evidence_status,
        "proposed_actions": proposed_actions,
        "approval_required": approval_required,
        "execution_source": execution_source if execution_source in {"platform", "external_manual", "unknown"} else "unknown",
        "status": "draft",
        "note": "草稿不调用外部工单系统；批准和执行必须走平台流程。",
    }
    return draft
