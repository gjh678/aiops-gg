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


def test_rejected_case_legacy_approve_remains_retired(tmp_path):
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "test"}).json()
    response = client.post(f"/api/team/{case['case_id']}/decision",
        json={"decision": "rejected", "actor": "reviewer", "reason": "evidence missing"})
    assert response.status_code == 200
    assert store.load(case["case_id"]).status.value == "rejected"
    retired = client.post(f"/api/team/{case['case_id']}/approve",
        json={"approved_by": "reviewer", "verification": {"result": "ok"}})
    assert retired.status_code == 410
    assert store.load(case["case_id"]).status.value == "rejected"


def test_legacy_actions_accept_benign_readonly_check(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path)
    calls = []

    def fake_execute(action, params, **kwargs):
        calls.append((action, params, kwargs))
        return {"id": "check-1", "action": action, "params": params,
                "risk": "readonly", "dry_run": False, "exit_code": 0,
                "stdout": "carts", "stderr": ""}

    monkeypatch.setattr("app.api.action_routes.execute", fake_execute)
    response = client.post("/api/actions/execute", json={
        "action": "container_list", "params": {}, "case_id": "ignored",
        "approved_by": "ignored", "note": "ordinary inventory check",
    })

    assert response.status_code == 200, response.text
    assert response.json()["risk"] == "readonly"
    assert calls == [("container_list", {}, {
        "case_id": "", "approved_by": "", "note": "ordinary inventory check",
    })]


def test_legacy_actions_reject_write_action_without_calling_executor(tmp_path, monkeypatch):
    client, _ = make_client(tmp_path)

    def must_not_execute(*args, **kwargs):
        raise AssertionError("write executor must not be called")

    monkeypatch.setattr("app.api.action_routes.execute", must_not_execute)
    response = client.post("/api/actions/execute", json={
        "action": "restart_container", "params": {"container": "carts"},
        "case_id": "T-IGNORED", "approved_by": "request actor",
    })

    assert response.status_code == 422
    assert "仅允许只读核查" in response.json()["detail"]


def test_command_rejects_newline():
    with pytest.raises(ActionError):
        build_command("restart_container", {"container": "nginx\\n"})
