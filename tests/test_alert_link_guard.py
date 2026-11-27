# -*- coding: utf-8 -*-
"""告警联单不能把已恢复的告警重新翻成处理中。"""

from __future__ import annotations

from app import alerts


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(alerts, "ALERT_DIR", tmp_path)
    monkeypatch.setattr(alerts, "ALERT_FILE", tmp_path / "alerts.jsonl")


def test_link_case_does_not_reopen_resolved_alert(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    alerts._rewrite([{
        "id": "a1", "state": "resolved", "status": "resolved",
        "fingerprint": "fp-1",
    }])

    assert alerts.link_case("a1", "C-LATE") == 0

    item = alerts.load_all()[0]
    assert item["state"] == "resolved"
    assert not item.get("case_id")


def test_link_case_marks_open_alert_investigating(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    alerts._rewrite([{
        "id": "a2", "state": "open", "status": "firing",
        "fingerprint": "fp-2",
    }])

    assert alerts.link_case("a2", "C-NEW") == 1

    item = alerts.load_all()[0]
    assert item["state"] == "investigating"
    assert item["case_id"] == "C-NEW"