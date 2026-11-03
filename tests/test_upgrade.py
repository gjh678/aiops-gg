"""融合升级的数据边界测试，不连接真实模型或服务器。"""
import pytest
from app.overview import build_history
from app.actions import build_command, ActionError
from tools.prometheus import PrometheusClient
from test_team_api import make_client


async def test_history_preserves_gaps(monkeypatch):
    async def fake(self, query, start, end, step):
        return {"data": {"result": [{"metric": {"instance": "host"}, "values": [[1, "2"], [2, "NaN"]]}]}}
    monkeypatch.setattr(PrometheusClient, "query_range", fake)
    data = await build_history("host")
    assert data["source"] == "prometheus"
    assert data["metrics"]["cpu"]["series"][0]["points"] == [[1.0, 2.0], [2.0, None]]


async def test_history_failure_is_not_zero(monkeypatch):
    async def fake(*args, **kwargs):
        raise RuntimeError("unavailable")
    monkeypatch.setattr(PrometheusClient, "query_range", fake)
    data = await build_history()
    assert data["metrics"]["cpu"]["available"] is False
    assert data["metrics"]["cpu"]["series"] == []


def test_fixture_rejected_by_production_ingest(tmp_path):
    client, _ = make_client(tmp_path)
    response = client.post("/api/alerts/webhook", json={"data_class": "synthetic_fixture"})
    assert response.status_code == 422


def test_rejected_case_cannot_be_approved(tmp_path):
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "test"}).json()
    response = client.post(f"/api/team/{case['case_id']}/decision",
        json={"decision": "rejected", "actor": "reviewer", "reason": "evidence missing"})
    assert response.status_code == 200
    assert store.load(case["case_id"]).status.value == "rejected"
    assert client.post(f"/api/team/{case['case_id']}/approve",
        json={"approved_by": "reviewer", "verification": {"result": "ok"}}).status_code == 409


def test_command_rejects_newline():
    with pytest.raises(ActionError):
        build_command("restart_container", {"container": "nginx\\n"})
