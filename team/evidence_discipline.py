# -*- coding: utf-8 -*-
"""门禁2/P1-3：证据纪律（当前证据优先、冲突显式化、证据不足降置信度）。

纯确定性逻辑，不调用模型、不访问网络：
- 汇总 evidence.freshness（由 evidence_audit 标注）；
- 当前 firing 告警与被排除候选冲突时，显式写入 evidence_conflicts；
- 根因仅由 stale 证据支撑 → historical_only_root_cause，禁止据此执行；
- Loki 等关键证据源不可达 → missing_sources + confidence 封顶 0.6 + pending_checks；
- 没有任何当前/近期证据却给出具体根因 → 禁止执行。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

CONFIDENCE_CAP = 0.6
_NONE_ROOTS = {"none", "unknown", "n/a", "na", "nil", "-", "无", "未知", "未发现故障", "误报"}
_FAILURE_MARKERS = (
    "connecterror", "connectionerror", "不可达", "不可用", "失败", "超时", "unavailable",
    "refused", "timed out", "timeout", "not found", "no module", "无法连接",
)


def _num(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _candidate_tokens(candidate: Any) -> set[str]:
    text = str(candidate or "").lower()
    tokens = set(re.findall(r"ms-[a-z0-9][a-z0-9_.-]*", text))
    if not tokens:
        head = re.split(r"[\s:：/()（）]+", text)[0]
        if head:
            tokens.add(head)
    return {t.rstrip(".:：") for t in tokens if t}


def _norm_service(value: Any) -> str:
    tokens = _candidate_tokens(value)
    return sorted(tokens)[0] if tokens else ""


def _dependency_edge(alert: dict[str, Any]) -> tuple[str, str] | None:
    name = str(alert.get("alertname") or "").lower()
    text = " ".join(str(alert.get(k) or "") for k in ("summary", "description")).lower()
    if "dependency" not in name and "依赖" not in text:
        return None
    match = re.search(
        r"(ms-[a-z0-9][a-z0-9_.-]*)\s*依赖\s*(?:[a-z0-9+.-]+://)?(ms-[a-z0-9][a-z0-9_.-]*)",
        text,
    )
    if match:
        return _norm_service(match.group(1)), _norm_service(match.group(2))
    source = _norm_service(alert.get("service") or alert.get("instance"))
    targets = _candidate_tokens(alert.get("dependency") or alert.get("target") or "")
    if source and targets:
        return source, sorted(targets)[0]
    return None


def _upstream_sources(edges: list[tuple[str, str]], roots: set[str]) -> set[str]:
    reverse: dict[str, set[str]] = {}
    for src, dst in edges:
        reverse.setdefault(dst, set()).add(src)
    seen = set(roots)
    stack = list(roots)
    while stack:
        node = stack.pop()
        for src in reverse.get(node, ()):
            if src not in seen:
                seen.add(src)
                stack.append(src)
    return seen


def assess_evidence_discipline(
    diagnosis: dict[str, Any], *, current_alerts: list[dict[str, Any]] | None = None,
    case_alert_id: str = "", now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    evidence = diagnosis.get("evidence") if isinstance(diagnosis.get("evidence"), list) else []
    freshness = {
        name: sum(1 for e in evidence if isinstance(e, dict) and e.get("freshness") == name)
        for name in ("current", "recent", "stale", "unknown")
    }
    current = [e for e in evidence if isinstance(e, dict) and e.get("freshness") in {"current", "recent"}]

    # 当前 firing 告警（排除本工单自身告警）。依赖方向上的下游症状不算根因冲突：
    # frontend → carts 的依赖失败，会同时产生 frontend 的延迟/错误率告警，
    # 这些是 carts 根因的症状，不能因为 frontend 被排除就反向判冲突。
    conflicts: list[dict[str, Any]] = []
    symptom_alerts: list[dict[str, Any]] = []
    alerts = [a for a in (current_alerts or []) if isinstance(a, dict)]
    edges = [edge for a in alerts if (edge := _dependency_edge(a))]
    supported_roots = _candidate_tokens(diagnosis.get("root_cause"))
    for action in diagnosis.get("proposed_actions") or []:
        if isinstance(action, dict):
            supported_roots |= _candidate_tokens(action.get("target"))
    symptom_sources = _upstream_sources(edges, supported_roots)

    for alert in alerts:
        if str(alert.get("id") or "") == str(case_alert_id or ""):
            continue
        if str(alert.get("status") or "").lower() != "firing":
            continue
        if str(alert.get("state") or "").lower() in {"resolved", "ignored"}:
            continue
        haystack = " ".join(str(alert.get(k) or "") for k in
                            ("alertname", "service", "instance", "summary", "description")).lower()
        for ex in diagnosis.get("excluded_candidates") or []:
            if not isinstance(ex, dict):
                continue
            tokens = _candidate_tokens(ex.get("candidate"))
            if not tokens or not any(tok in haystack for tok in tokens):
                continue
            edge = _dependency_edge(alert)
            downstream_symptom = bool(
                edge and edge[0] in tokens and edge[1] in supported_roots
            )
            if not downstream_symptom:
                downstream_symptom = any(
                    src in tokens and dst in supported_roots for src, dst in edges
                )
            if not downstream_symptom and "dependency" in str(alert.get("alertname") or "").lower():
                downstream_symptom = bool(tokens & symptom_sources)
            item = {
                "alert_id": alert.get("id"), "alertname": alert.get("alertname"),
                "excluded_candidate": ex.get("candidate"),
            }
            if downstream_symptom:
                item["reason"] = (
                    f"当前 firing 告警 {alert.get('alertname')} 是依赖链下游症状，"
                    f"不视为与排除项「{ex.get('candidate')}」的根因冲突"
                )
                symptom_alerts.append(item)
            else:
                item["reason"] = f"当前 firing 告警 {alert.get('alertname')} 与排除项「{ex.get('candidate')}」冲突"
                conflicts.append(item)

    # 关键证据源缺失：从 evidence 中识别 Loki/日志源不可达
    missing: set[str] = set()
    for ev in evidence:
        if not isinstance(ev, dict):
            continue
        source = str(ev.get("source") or "").lower()
        tool = str(ev.get("tool") or "").lower()
        text = " ".join(str(ev.get(k) or "") for k in ("summary", "value", "reason", "error")).lower()
        if source in {"loki", "log", "logs"} or "loki" in tool or "log" in tool:
            if any(marker in text for marker in _FAILURE_MARKERS):
                missing.add("loki")
    context_text = " ".join(
        [str(diagnosis.get("summary") or "")]
        + [str(x) for x in (diagnosis.get("pending_checks") or [])]
    ).lower()
    if "loki" in context_text and any(marker in context_text for marker in _FAILURE_MARKERS):
        missing.add("loki")

    support_ids = {
        str(ref)
        for finding in (diagnosis.get("findings") or [])
        if isinstance(finding, dict)
        for ref in (finding.get("support_evidence_refs") or finding.get("evidence_refs") or [])
    }
    support = [e for e in evidence if isinstance(e, dict) and str(e.get("id") or "") in support_ids]
    root = str(diagnosis.get("root_cause") or "").strip().lower()
    concrete_root = bool(root) and root not in _NONE_ROOTS
    historical_only = bool(concrete_root and support and all(e.get("freshness") == "stale" for e in support))
    no_current = not current

    pending = [str(x) for x in (diagnosis.get("pending_checks") or []) if str(x).strip()]
    if historical_only:
        pending.append("根因仅由历史证据支撑，需补当前探针/当前指标确认")
    if conflicts:
        pending.append("存在与排除项冲突的当前 firing 告警，需重新核对依赖健康")
    if missing:
        pending.append("关键证据源不可用：" + ", ".join(sorted(missing)))
    if concrete_root and no_current:
        pending.append("没有任何当前/近期证据，根因待确认")
    pending = list(dict.fromkeys(pending))

    confidence = _num(diagnosis.get("confidence"))
    capped = bool(historical_only or conflicts or missing or (concrete_root and no_current))
    if capped and confidence is not None:
        confidence = min(confidence, CONFIDENCE_CAP)

    return {
        "freshness": freshness,
        "current_evidence": len(current),
        "evidence_conflicts": conflicts,
        "symptom_alerts": symptom_alerts,
        "missing_sources": sorted(missing),
        "historical_only_root_cause": historical_only,
        "no_current_evidence": no_current,
        "confidence": confidence,
        "confidence_capped": capped,
        "pending_checks": pending,
        "block_action": bool(historical_only or conflicts or (concrete_root and no_current)),
    }


def apply_evidence_discipline(
    diagnosis: dict[str, Any], *, current_alerts: list[dict[str, Any]] | None = None,
    case_alert_id: str = "", now: datetime | None = None,
) -> dict[str, Any]:
    out = dict(diagnosis or {})
    result = assess_evidence_discipline(out, current_alerts=current_alerts,
                                        case_alert_id=case_alert_id, now=now)
    out["evidence_freshness"] = result["freshness"]
    out["evidence_conflicts"] = result["evidence_conflicts"]
    out["symptom_alerts"] = result["symptom_alerts"]
    out["missing_sources"] = result["missing_sources"]
    out["historical_only_root_cause"] = result["historical_only_root_cause"]
    out["evidence_discipline"] = result
    if result["confidence_capped"] and result["confidence"] is not None:
        out["confidence"] = result["confidence"]
    out["pending_checks"] = result["pending_checks"]
    return out