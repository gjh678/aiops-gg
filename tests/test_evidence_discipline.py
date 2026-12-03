# -*- coding: utf-8 -*-
"""门禁2/P1-3：当前证据优先、历史根因禁止执行、冲突告警必须显式暴露。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from team.evidence_audit import audit_diagnosis
from team.evidence_discipline import assess_evidence_discipline

NOW = datetime(2026, 12, 2, 16, 0, tzinfo=timezone.utc)


def _ev(eid: str, at: str | None, *, source: str = "prometheus", value: str = "10.58s") -> dict:
    item = {"id": eid, "tool": source, "metric": "latency", "value": value,
            "unit": "ms", "source": source, "summary": "观测"}
    if at:
        item["at"] = at
    return item


def _diag(evidence: list[dict], *, root: str = "ms-orders", confidence: float = 0.8,
          excluded: list[dict] | None = None) -> dict:
    return {
        "root_cause": root, "confidence": confidence, "summary": "测试诊断",
        "findings": [{"id": "F1", "claim": "根因结论", "support_evidence_refs": [evidence[0]["id"]], "confidence": confidence}],
        "evidence": evidence, "excluded_candidates": excluded or [],
    }


def test_freshness_marks_current_recent_stale_and_unknown():
    out = audit_diagnosis(_diag([
        _ev("E1", (NOW - timedelta(seconds=10)).isoformat()),
        _ev("E2", (NOW - timedelta(seconds=300)).isoformat()),
        _ev("E3", (NOW - timedelta(seconds=1000)).isoformat()),
        _ev("E4", None),
    ]), observed_at=NOW.isoformat(), now=NOW)
    ev = {e["id"]: e for e in out["evidence"]}
    assert ev["E1"]["freshness"] == "current"
    assert ev["E2"]["freshness"] == "recent"
    assert ev["E3"]["freshness"] == "stale"
    assert ev["E4"]["freshness"] == "unknown"
    assert ev["E1"]["age_s"] <= 10
    assert ev["E3"]["age_s"] >= 1000


def test_historical_only_root_cause_blocks_action():
    d = audit_diagnosis(_diag([_ev("E1", (NOW - timedelta(minutes=50)).isoformat())]),
                        observed_at=NOW.isoformat(), now=NOW)
    r = assess_evidence_discipline(d, current_alerts=[], now=NOW)
    assert r["historical_only_root_cause"] is True
    assert r["block_action"] is True
    assert r["confidence"] <= 0.6
    assert r["pending_checks"]


def test_conflicting_current_firing_alert_is_not_silently_ignored():
    excluded = [{"candidate": "ms-redis", "reason": "ms_dependency_up=1", "evidence_refs": ["E1"]}]
    d = audit_diagnosis(_diag([_ev("E1", NOW.isoformat())], excluded=excluded),
                        observed_at=NOW.isoformat(), now=NOW)
    alerts = [{"id": "a2", "alertname": "DependencyDown", "service": "ms-redis",
               "instance": "ms-redis:6379", "status": "firing", "state": "open",
               "summary": "Redis 依赖不可用"}]
    r = assess_evidence_discipline(d, current_alerts=alerts, case_alert_id="a1", now=NOW)
    assert r["evidence_conflicts"]
    assert r["block_action"] is True
    assert r["confidence"] <= 0.6


def test_missing_loki_caps_confidence_but_current_evidence_can_still_pass():
    evidence = [
        _ev("E1", NOW.isoformat(), source="docker", value="running"),
        _ev("E2", NOW.isoformat(), source="loki", value="ConnectError: 不可达"),
    ]
    d = audit_diagnosis(_diag(evidence), observed_at=NOW.isoformat(), now=NOW)
    r = assess_evidence_discipline(d, current_alerts=[], now=NOW)
    assert "loki" in r["missing_sources"]
    assert r["confidence"] <= 0.6
    assert r["pending_checks"]
    assert r["block_action"] is False  # 当前容器/探针证据仍充分，不因 Loki 缺失一律拦死


def test_current_conclusive_evidence_is_not_blocked():
    d = audit_diagnosis(_diag([_ev("E1", NOW.isoformat(), source="docker", value="running")]),
                        observed_at=NOW.isoformat(), now=NOW)
    r = assess_evidence_discipline(d, current_alerts=[], now=NOW)
    assert r["historical_only_root_cause"] is False
    assert r["evidence_conflicts"] == []
    assert r["block_action"] is False
    assert r["confidence"] == 0.8


def test_dependency_symptom_alerts_do_not_conflict_with_excluded_source():
    excluded = [{"candidate": "ms-frontend", "reason": "frontend 进程正常", "evidence_refs": ["E1"]}]
    d = audit_diagnosis(
        _diag([_ev("E1", NOW.isoformat())], root="ms-carts", excluded=excluded),
        observed_at=NOW.isoformat(), now=NOW,
    )
    alerts = [
        {"id": "a2", "alertname": "MicroserviceDependencyDown", "service": "ms-frontend",
         "instance": "ms-frontend:8081", "status": "firing", "state": "open",
         "summary": "ms-frontend 依赖 http://ms-carts:8082 不可用"},
        {"id": "a3", "alertname": "MicroserviceHighLatency", "service": "ms-frontend",
         "instance": "ms-frontend:8081", "status": "firing", "state": "open",
         "summary": "ms-frontend 平均延迟 >1s"},
    ]
    r = assess_evidence_discipline(d, current_alerts=alerts, case_alert_id="a1", now=NOW)
    assert r["evidence_conflicts"] == []
    assert len(r["symptom_alerts"]) >= 2
    assert r["block_action"] is False


def test_loki_missing_in_summary_is_detected():
    d = _diag([_ev("E1", NOW.isoformat())])
    d["summary"] = "Loki 不可用，无法关联日志"
    r = assess_evidence_discipline(d, current_alerts=[], now=NOW)
    assert "loki" in r["missing_sources"]
    assert r["confidence"] <= 0.6


def test_transitive_dependency_symptoms_do_not_conflict():
    excluded = [
        {"candidate": "ms-frontend", "reason": "frontend 进程正常", "evidence_refs": ["E1"]},
        {"candidate": "ms-carts", "reason": "carts 进程正常", "evidence_refs": ["E1"]},
    ]
    d = audit_diagnosis(
        _diag([_ev("E1", NOW.isoformat())], root="ms-redis", excluded=excluded),
        observed_at=NOW.isoformat(), now=NOW,
    )
    alerts = [
        {"id": "a2", "alertname": "MicroserviceDependencyDown", "service": "ms-carts",
         "status": "firing", "state": "open",
         "summary": "ms-carts 依赖 redis://ms-redis:6379 不可用"},
        {"id": "a3", "alertname": "MicroserviceDependencyDown", "service": "ms-frontend",
         "status": "firing", "state": "open",
         "summary": "ms-frontend 依赖 http://ms-carts:8082 不可用"},
    ]
    r = assess_evidence_discipline(d, current_alerts=alerts, case_alert_id="a1", now=NOW)
    assert r["evidence_conflicts"] == []
    assert len(r["symptom_alerts"]) >= 2
    assert r["block_action"] is False