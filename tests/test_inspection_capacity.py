# -*- coding: utf-8 -*-
"""P1：容量预测接入巡检日报。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from app.inspection import ProbeResult, run_inspection


def _scope(tmp_path: Path) -> Path:
    path = tmp_path / "scope.json"
    path.write_text(
        '{"scope":"cap-scope","timezone":"Asia/Shanghai",'
        '"checks":[{"id":"http-1","type":"http","asset":"a","target":"http://x/"}]}',
        encoding="utf-8",
    )
    return path


def test_inspection_report_contains_capacity(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("app.inspection._run_check", lambda check, timeout: ProbeResult("healthy", "ok", 1))
    monkeypatch.setattr(
        "app.inspection.forecast_disks",
        lambda horizon_days=7: {
            "horizon_days": horizon_days,
            "data_status": "ok",
            "warning_count": 1,
            "items": [{
                "device": "/dev/vda3",
                "mountpoint": "/",
                "used_percent": 88.0,
                "days_to_full": 4.2,
                "severity": "critical",
            }],
        },
    )
    report = run_inspection(
        scope_path=_scope(tmp_path),
        db_path=tmp_path / "inspection.db",
        report_dir=tmp_path / "reports",
        window_date="2026-11-24",
        now=datetime(2026, 11, 24, 9, 0),
        include_capacity=True,
    )
    assert report["capacity"]["data_status"] == "ok"
    assert report["capacity"]["items"][0]["severity"] == "critical"
    markdown = Path(report["report_path"]).read_text(encoding="utf-8")
    assert "容量预测" in markdown
    assert "/dev/vda3" in markdown


def test_capacity_failure_does_not_break_inspection(monkeypatch, tmp_path: Path):
    monkeypatch.setattr("app.inspection._run_check", lambda check, timeout: ProbeResult("healthy", "ok", 1))
    monkeypatch.setattr("app.inspection.forecast_disks", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("prom down")))
    report = run_inspection(
        scope_path=_scope(tmp_path),
        db_path=tmp_path / "inspection.db",
        report_dir=tmp_path / "reports",
        window_date="2026-11-24",
        include_capacity=True,
    )
    assert report["capacity"]["data_status"] == "missing"
    assert "prom down" in report["capacity"]["error"]
