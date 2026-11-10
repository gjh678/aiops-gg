"""告警/工单只读上下文测试。"""

import json

from app import alerts as alert_store
from app.config import get_settings
from app.operational_context import build_operational_context


def test_operational_context_reads_recent_alert_and_ticket(tmp_path, monkeypatch):
    alert_file = tmp_path / "alerts.jsonl"
    alert_file.write_text(
        json.dumps(
            {
                "id": "abc1234567",
                "alertname": "InstanceDown",
                "severity": "critical",
                "state": "open",
                "instance": "127.0.0.1:9100",
                "service": "node-exporter",
                "summary": "抓取目标不可达",
                "description": "测试告警",
                "received_at": "2026-11-10T20:00:00+08:00",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(alert_store, "ALERT_FILE", alert_file)
    monkeypatch.setattr(alert_store, "ALERT_DIR", tmp_path)

    case_id = "C20261110-200000-abcd"
    case_dir = tmp_path / "tickets" / case_id
    case_dir.mkdir(parents=True)
    (case_dir / "case.json").write_text(
        json.dumps(
            {
                "case_id": case_id,
                "alert": "InstanceDown 测试告警",
                "status": "closed",
                "created_at": "2026-11-10T20:00:00+08:00",
                "updated_at": "2026-11-10T20:01:00+08:00",
                "alert_id": "abc1234567",
                "priority": "P1",
                "affected_services": ["node-exporter"],
                "role_runs": [],
                "diagnosis": {"root_cause": "node-exporter 掉线"},
                "remediation": {"summary": "重启 node-exporter"},
                "approval": {"actor": "tester"},
                "verification": {"passed": True},
                "closure": {"report": "已恢复"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(get_settings(), "tickets_dir", str(tmp_path / "tickets"))

    context = build_operational_context(f"工单 {case_id} 的详情，以及最近告警")
    assert "【最近告警】" in context.text
    assert "InstanceDown" in context.text
    assert f"【指定工单详情】{case_id}" in context.text
    assert "node-exporter 掉线" in context.text
    assert any(item.source.endswith("case.json") for item in context.citations)


def test_operational_context_empty_is_explicit(tmp_path, monkeypatch):
    monkeypatch.setattr(alert_store, "ALERT_FILE", tmp_path / "missing.jsonl")
    monkeypatch.setattr(alert_store, "ALERT_DIR", tmp_path)
    monkeypatch.setattr(get_settings(), "tickets_dir", str(tmp_path / "empty-tickets"))

    context = build_operational_context("最近告警有哪些")
    assert "当前没有落盘告警记录" in context.text
    assert "当前没有落盘工单记录" in context.text
