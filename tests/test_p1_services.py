# -*- coding: utf-8 -*-
"""P1 只读能力：SLO、工单草稿、日志摘要。"""

from __future__ import annotations

from types import SimpleNamespace

from app.log_analysis import analyze_docker_logs
from app.slo import SLOTarget, ProbeSample, evaluate_target, evaluate_targets
from app.ticket_draft import build_ticket_draft


def test_slo_healthy_target():
    def probe(url, expected, timeout):
        return ProbeSample(True, 200, 40)

    result = evaluate_target(
        SLOTarget("orders", "http://orders/health", expected_status=200, max_latency_ms=500, attempts=3),
        probe=probe,
    )

    assert result["status"] == "healthy"
    assert result["slo_pass"] is True
    assert result["availability"] == 1.0
    assert result["evidence_id"].startswith("slo-")


def test_slo_degraded_and_anomaly_are_distinct():
    def degraded(url, expected, timeout):
        return ProbeSample(False, 503, 900, "HTTP 503")

    result = evaluate_target(
        SLOTarget("orders", "http://orders/health", attempts=3, max_latency_ms=500),
        probe=degraded,
    )
    assert result["status"] == "anomaly"
    assert result["slo_pass"] is False
    assert result["error_rate"] == 1.0

    def mixed(url, expected, timeout):
        return ProbeSample(True, 200, 50)

    # 通过替换成混合结果，验证“部分失败”是 degraded，而不是 healthy。
    samples = [ProbeSample(True, 200, 50), ProbeSample(False, 503, 80), ProbeSample(True, 200, 50)]
    it = iter(samples)
    result = evaluate_target(
        SLOTarget("orders", "http://orders/health", attempts=3, max_latency_ms=500),
        probe=lambda *_: next(it),
    )
    assert result["status"] == "degraded"
    assert result["slo_pass"] is False


def test_slo_invalid_config_is_missing():
    result = evaluate_target(SLOTarget("", "", attempts=3))
    assert result["status"] == "missing"
    assert result["slo_pass"] is False
    assert result["attempts"] == 0


def test_slo_batch_summary():
    def probe(url, expected, timeout):
        return ProbeSample(True, 200, 25)

    result = evaluate_targets(
        [SLOTarget("orders", "http://orders/health"), SLOTarget("carts", "http://carts/health")],
        probe=probe,
    )
    assert result["count"] == 2
    assert result["summary"]["healthy"] == 2
    assert result["slo_pass"] is True


def test_ticket_draft_without_evidence_marks_pending():
    draft = build_ticket_draft(
        alert={"alertname": "InstanceDown", "instance": "orders", "severity": "critical"},
        diagnosis={"observed_symptoms": ["订单请求失败"], "root_cause_hypothesis": "下游不可达"},
        evidence=[],
        remediation={"steps": [{"id": "S1", "action": "重启订单服务", "command": "docker restart orders"}]},
    )
    assert draft["status"] == "draft"
    assert draft["evidence_status"] == "missing"
    assert draft["open_questions"]
    assert "尚缺可引用证据" in draft["root_cause_hypothesis"]
    assert draft["approval_required"] is True


def test_ticket_draft_with_evidence_has_ids():
    draft = build_ticket_draft(
        alert={"alertname": "InstanceDown", "instance": "orders", "severity": "warning"},
        diagnosis={"observed_symptoms": ["订单请求失败"], "open_questions": ["下游是否恢复"]},
        evidence=[{"evidence_id": "ev-123"}, {"evidence_id": "ev-456"}, {"evidence_id": "ev-123"}],
        execution_source="external_manual",
    )
    assert draft["evidence_ids"] == ["ev-123", "ev-456"]
    assert draft["evidence_status"] == "ok"
    assert draft["execution_source"] == "external_manual"


def test_log_analysis_redacts_and_counts():
    output = "2026-11-24T10:00:00 error token=abc123\n2026-11-24T10:00:01 warning timeout\n2026-11-24T10:00:02 info ok\n"
    runner = lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout=output, stderr="")
    result = analyze_docker_logs("ms-orders", tail=10, since="15m", runner=runner)
    assert result["status"] == "ok"
    assert result["error_lines"] == 1
    assert result["warning_lines"] == 1
    assert "abc123" not in "".join(result["sample"])
    assert result["evidence_id"].startswith("log-")


def test_log_analysis_missing_container_is_not_healthy():
    runner = lambda *args, **kwargs: SimpleNamespace(returncode=1, stdout="", stderr="Error: No such container: nope")
    result = analyze_docker_logs("nope", runner=runner)
    assert result["status"] == "missing"
    assert result["line_count"] == 0
