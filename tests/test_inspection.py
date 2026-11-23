# -*- coding: utf-8 -*-
"""P0 巡检：覆盖率、观测缺失、日报幂等和执行尝试留痕。"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import pytest

from app.inspection import (
    InspectionScheduler,
    InspectionStore,
    ProbeResult,
    load_scope,
    run_inspection,
)


@pytest.fixture()
def scope_file(tmp_path: Path) -> Path:
    payload = {
        "scope": "test-scope",
        "timezone": "Asia/Shanghai",
        "checks": [
            {"id": "healthy-1", "type": "http", "asset": "a", "target": "http://x/"},
            {"id": "anomaly-1", "type": "http", "asset": "b", "target": "http://y/"},
            {"id": "missing-1", "type": "prometheus", "asset": "c", "query": "up"},
            {"id": "healthy-2", "type": "docker", "asset": "d", "target": "d"},
        ],
    }
    path = tmp_path / "scope.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _fake_check(check, timeout_s):
    if check["id"] == "anomaly-1":
        return ProbeResult("anomaly", "HTTP 探测失败", 7)
    if check["id"] == "missing-1":
        return ProbeResult("missing", "查询无样本", 3)
    return ProbeResult("healthy", "ok", 1)


def test_load_scope_rejects_duplicate_ids(tmp_path: Path):
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({
        "scope": "x",
        "checks": [
            {"id": "a", "type": "http", "target": "http://x/"},
            {"id": "a", "type": "http", "target": "http://y/"},
        ],
    }), encoding="utf-8")
    with pytest.raises(ValueError, match="重复"):
        load_scope(path)


def test_run_inspection_reports_coverage_and_missing(scope_file: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr("app.inspection._run_check", _fake_check)
    report = run_inspection(
        scope_path=scope_file,
        db_path=tmp_path / "inspection.db",
        report_dir=tmp_path / "reports",
        window_date="2026-11-23",
        now=datetime(2026, 11, 23, 14, 0),
    )
    assert report["coverage"] == {"numerator": 3, "denominator": 4, "ratio": 0.75}
    assert report["healthy_count"] == 2
    assert report["anomaly_count"] == 1
    assert report["missing_count"] == 1
    assert report["unobservable_assets"] == ["c"]
    assert report["model_status"] == "fallback"
    assert report["task_type"] == "daily_inspection"
    assert Path(report["report_path"]).exists()

    store = InspectionStore(tmp_path / "inspection.db")
    attempts = store.attempts(scope="test-scope", window_date="2026-11-23")
    assert len(attempts) == 1
    assert attempts[0]["status"] == "success"


def test_rerun_keeps_one_current_report_and_keeps_attempt_history(scope_file: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setattr("app.inspection._run_check", _fake_check)
    kwargs = dict(
        scope_path=scope_file,
        db_path=tmp_path / "inspection.db",
        report_dir=tmp_path / "reports",
        window_date="2026-11-23",
    )
    first = run_inspection(**kwargs)
    second = run_inspection(**kwargs)

    store = InspectionStore(tmp_path / "inspection.db")
    reports = store.list_reports(scope="test-scope")
    attempts = store.attempts(scope="test-scope", window_date="2026-11-23")
    assert len(reports) == 1
    assert len(attempts) == 2
    assert first["report_id"] == second["report_id"]
    assert second["attempt"] == 2
    assert {a["status"] for a in attempts} == {"success"}


def test_scheduler_window_gate(tmp_path: Path):
    scheduler = InspectionScheduler(
        scope_path=tmp_path / "scope.json",
        db_path=tmp_path / "inspection.db",
        report_dir=tmp_path / "reports",
        daily_at="08:30",
    )
    assert scheduler.should_run(datetime(2026, 11, 23, 7, 0)) is False
    assert scheduler.should_run(datetime(2026, 11, 23, 9, 0)) is True
    scheduler.last_run_date = "2026-11-23"
    assert scheduler.should_run(datetime(2026, 11, 23, 9, 1)) is False
