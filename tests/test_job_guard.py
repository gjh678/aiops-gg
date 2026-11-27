# -*- coding: utf-8 -*-
"""手动开案护栏：同一告警已有工单/已恢复时不能再开新案。"""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.api import team_routes
from app.api.team_routes import check_alert_job_guard
from team.orchestrator import TeamCase, TeamStatus
from team.store import TicketStore


@pytest.fixture
def store(tmp_path):
    return TicketStore(tmp_path)


def _case(case_id: str, status: TeamStatus) -> TeamCase:
    case = TeamCase(case_id=case_id, alert="测试告警")
    case.status = status
    return case


def test_active_case_blocks_duplicate_job(store, monkeypatch):
    store.save(_case("C-EXISTING", TeamStatus.AWAITING_APPROVAL))
    monkeypatch.setattr(team_routes.alerts, "load_all", lambda: [{
        "id": "a1", "state": "investigating", "status": "firing",
        "case_id": "C-EXISTING",
    }])

    with pytest.raises(HTTPException) as exc:
        check_alert_job_guard("a1", store)

    assert exc.value.status_code == 409
    assert "C-EXISTING" in str(exc.value.detail)


def test_resolved_alert_blocks_new_job(store, monkeypatch):
    monkeypatch.setattr(team_routes.alerts, "load_all", lambda: [{
        "id": "a2", "state": "resolved", "status": "resolved", "case_id": "",
    }])

    with pytest.raises(HTTPException) as exc:
        check_alert_job_guard("a2", store)

    assert exc.value.status_code == 409
    assert "已恢复" in str(exc.value.detail)


def test_closed_case_does_not_block_firing_alert(store, monkeypatch):
    store.save(_case("C-OLD", TeamStatus.CLOSED))
    monkeypatch.setattr(team_routes.alerts, "load_all", lambda: [{
        "id": "a3", "state": "investigating", "status": "firing",
        "case_id": "C-OLD",
    }])

    check_alert_job_guard("a3", store)  # 不抛异常


def test_unknown_or_missing_alert_id_is_allowed(store, monkeypatch):
    monkeypatch.setattr(team_routes.alerts, "load_all", lambda: [])
    check_alert_job_guard("", store)
    check_alert_job_guard("not-found", store)