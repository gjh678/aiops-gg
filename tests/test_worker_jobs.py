# -*- coding: utf-8 -*-
"""自动开案进度可见性回归：worker 跑的自动工单必须登记进 jobs 观察器，
否则工作台 /api/team/jobs 看不到自动诊断进度（用户不知道有没有在跑）。
"""
from __future__ import annotations

import asyncio

import pytest

from app import worker as worker_mod
from app.config import get_settings
from app.events import EventStore
from app.team_jobs import jobs
from team.orchestrator import TeamCase, TeamStatus


class FakeOrch:
    """ honoring 传入的 case_id，停在 awaiting_approval。"""

    async def start(self, alert, *, case_id=None, alert_id=""):
        case = TeamCase(case_id=case_id or "C-FAKE", alert=alert, alert_id=alert_id)
        case.status = TeamStatus.AWAITING_APPROVAL
        case.diagnosis = {"root_cause": "ms-orders"}
        case.remediation = {"steps": [{"command": "docker restart ms-orders"}]}
        return case


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setattr(worker_mod.alerts, "link_case", lambda *a, **k: None)
    get_settings.cache_clear()
    jobs._jobs.clear()
    yield
    jobs._jobs.clear()
    get_settings.cache_clear()


def _seed_event(tmp_path):
    store = EventStore(tmp_path / "events.db")
    store.enqueue({
        "id": "a1", "fingerprint": "fp1", "alertname": "OrderBusinessDown",
        "severity": "critical", "labels": {"asset_id": "host-cloud-01"},
        "summary": "下单业务探测连续失败",
    })
    return store


def test_auto_case_registers_job_progress(tmp_path):
    store = _seed_event(tmp_path)
    w = worker_mod.DiagnosisWorker(store, lambda: FakeOrch(), tickets_dir=str(tmp_path / "tickets"))

    assert asyncio.run(w.tick()) == 1

    cid = store.recent(1)[0]["case_id"]
    snap = jobs.snapshot(cid)
    assert snap is not None, "自动工单没有登记进 jobs，工作台看不到进度"
    assert snap["source"] == "auto"
    assert snap["state"] == "completed"  # awaiting_approval 视为诊断完成、待批准


def test_auto_case_failure_marks_job_failed(tmp_path):
    store = _seed_event(tmp_path)

    class BoomOrch:
        async def start(self, alert, *, case_id=None, alert_id=""):
            raise RuntimeError("model down")

    w = worker_mod.DiagnosisWorker(store, lambda: BoomOrch(), tickets_dir=str(tmp_path / "tickets"))
    asyncio.run(w.tick())

    failed = [s for s in jobs.list_snapshots() if s["state"] == "failed"]
    assert failed, "自动开案失败时 jobs 应标记 failed，而不是无声无息"
    assert failed[0]["source"] == "auto"