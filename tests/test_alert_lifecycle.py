from __future__ import annotations

from datetime import datetime

from app import alerts


def _write_alert(tmp_path, monkeypatch):
    monkeypatch.setattr(alerts, "ALERT_DIR", tmp_path)
    monkeypatch.setattr(alerts, "ALERT_FILE", tmp_path / "alerts.jsonl")
    alerts.save([
        {
            "id": "a1",
            "received_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": "firing",
            "state": alerts.STATE_OPEN,
            "alertname": "TestAlert",
            "severity": "warning",
            "instance": "host-1",
            "service": "svc",
            "labels": {},
            "summary": "test",
            "description": "",
            "starts_at": "",
            "fingerprint": "fp-1",
            "source": "test",
            "data_class": "test",
        }
    ])


def test_silence_and_unsilence(tmp_path, monkeypatch):
    _write_alert(tmp_path, monkeypatch)
    assert alerts.silence("a1", "tester", "maintenance", 30) == 1
    item = alerts.load_all()[0]
    assert item["silenced_until"]
    assert item["silenced_by"] == "tester"
    assert item["silenced_reason"] == "maintenance"
    assert alerts.stats()["silenced"] == 1
    assert alerts.recent(1)[0]["silenced"] is True
    assert alerts.unsilence("a1") == 1
    assert alerts.stats()["silenced"] == 0


def test_silence_finished_alert_is_rejected(tmp_path, monkeypatch):
    _write_alert(tmp_path, monkeypatch)
    alerts.ack("a1", "tester", "duplicate")
    assert alerts.silence("a1", "tester", "maintenance", 30) == 0
