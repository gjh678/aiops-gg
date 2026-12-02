# -*- coding: utf-8 -*-
"""任务一：订单业务恢复探针。

业务探针验的是「下单链路是否真的可用」，不是 HTTP 200：
orders 的 /work 在依赖不可用时返回 502 + status=degraded；
即使某天状态码伪装成 200，只要业务结果为 degraded 也必须判失败。

验收口径：
- 同一业务探针连续 3 次通过才算恢复；
- 命令执行成功但业务未恢复 → 工单保持已批准，不许关单；
- 人工修复只记 external_manual，不得冒充平台自动执行。
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from app import business_probe
from app.api import team_routes
from app.business_probe import (
    BusinessProbe,
    BusinessSample,
    evaluate_payload,
    load_business_probes,
    run_sample,
)
from app.config import get_settings
from app.main import create_app
from app.recovery import Probe, RecoveryChecker
from team.orchestrator import TeamStatus
from team.store import TicketStore


HEALTHY_BODY = {
    "service": "ms-orders",
    "status": "ok",
    "deps": {"http://ms-carts:8082": {"ok": True, "latency_ms": 2.1}},
}
DEGRADED_BODY = {
    "service": "ms-orders",
    "status": "degraded",
    "deps": {"http://ms-carts:8082": {"ok": False, "latency_ms": 1000.0}},
}


def order_probe(**overrides) -> BusinessProbe:
    data = dict(
        alertname="OrderBusinessDown",
        name="order_create",
        url="http://127.0.0.1:8084/work",
        expect={"service": "ms-orders", "status": "ok"},
        require_nonempty=("deps",),
        all_true=("deps.*.ok",),
        min_samples=3,
        interval_s=0.001,
        max_wait_s=5.0,
    )
    data.update(overrides)
    return BusinessProbe(**data)


def sample(ok: bool, reason: str = "") -> BusinessSample:
    return BusinessSample(
        ok=ok,
        reason=reason or ("业务结果符合预期" if ok else "HTTP 502"),
        status_code=200 if ok else 502,
    )


# --------------------------------------------------------------------------
# 业务结果断言：HTTP 200 不等于业务成功
# --------------------------------------------------------------------------

def test_healthy_business_payload_passes():
    ok, checks, reason = evaluate_payload(HEALTHY_BODY, order_probe())
    assert ok is True
    assert all(c["ok"] for c in checks)
    assert "通过" in reason


def test_http_200_with_degraded_status_is_still_failure():
    ok, checks, _ = evaluate_payload(DEGRADED_BODY, order_probe())
    assert ok is False
    failed = {c["path"] for c in checks if not c["ok"]}
    assert "status" in failed
    assert "deps.*.ok" in failed


def test_missing_deps_is_failure():
    ok, _, reason = evaluate_payload({"service": "ms-orders", "status": "ok"}, order_probe())
    assert ok is False
    assert "deps" in reason


def test_wrong_service_is_failure():
    ok, _, _ = evaluate_payload(dict(HEALTHY_BODY, service="ms-frontend"), order_probe())
    assert ok is False


def test_dependency_not_ok_is_failure():
    body = {
        "service": "ms-orders",
        "status": "ok",
        "deps": {"http://ms-carts:8082": {"ok": False}},
    }
    ok, _, _ = evaluate_payload(body, order_probe())
    assert ok is False


# --------------------------------------------------------------------------
# 真实 HTTP：状态码 + JSON 解析
# --------------------------------------------------------------------------

@pytest.fixture
def json_endpoint():
    state = {"status": 200, "body": b"{}"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = state["body"]
            self.send_response(state["status"])
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/work", state
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_run_sample_rejects_200_degraded_over_real_http(json_endpoint):
    url, state = json_endpoint
    state["body"] = json.dumps(DEGRADED_BODY).encode()

    result = run_sample(order_probe(url=url))

    assert result.ok is False
    assert result.status_code == 200       # 状态码确实是 200
    assert "status" in result.reason       # 但业务断言把它拦下来了


def test_run_sample_accepts_healthy_over_real_http(json_endpoint):
    url, state = json_endpoint
    state["body"] = json.dumps(HEALTHY_BODY).encode()

    result = run_sample(order_probe(url=url))

    assert result.ok is True
    assert result.status_code == 200
    assert result.checks


def test_run_sample_connection_error_is_failure():
    result = run_sample(order_probe(url="http://127.0.0.1:1/work", timeout_s=0.5))
    assert result.ok is False
    assert "失败" in result.reason


# --------------------------------------------------------------------------
# 配置加载
# --------------------------------------------------------------------------

def test_default_config_contains_order_business_probe():
    probes = load_business_probes()
    assert "OrderBusinessDown" in probes
    probe = probes["OrderBusinessDown"]
    assert probe.url.endswith(":8084/shop/probe")
    assert probe.min_samples == 3


def test_broken_config_is_ignored(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_business_probes(path) == {}


def test_invalid_entries_are_skipped(tmp_path):
    path = tmp_path / "probes.json"
    path.write_text(
        json.dumps({"probes": [
            {"alertname": "NoUrl"},
            {"alertname": "OrderBusinessDown", "url": "http://127.0.0.1:9/work"},
        ]}),
        encoding="utf-8",
    )
    probes = load_business_probes(path)
    assert set(probes) == {"OrderBusinessDown"}


# --------------------------------------------------------------------------
# 连续采样：3 次都过才算恢复
# --------------------------------------------------------------------------

class FakeProm:
    def __init__(self) -> None:
        self.calls = 0

    async def query(self, promql):
        self.calls += 1
        return {"status": "success", "data": {"result": []}}

    async def alerts(self):
        return {"status": "success", "data": {"alerts": []}}

    async def rules(self):
        return {"status": "success", "data": {"groups": []}}


@pytest.mark.asyncio
async def test_three_consecutive_passes_are_required():
    sequence = [
        sample(False), sample(True), sample(True),
        sample(False), sample(True), sample(True), sample(True),
    ]
    checker = RecoveryChecker(
        FakeProm(),
        interval_s=0.001,
        max_wait_s=5,
        business_probes={"OrderBusinessDown": order_probe()},
        business_fetch=lambda probe: sequence.pop(0),
    )

    result = await checker.wait_recovered("OrderBusinessDown")

    assert result.passed is True
    assert result.mode == "business_probe"
    assert result.attempts == 7          # 前三次被一次失败打断，重新累计
    assert result.samples == [0.0, 1.0, 1.0, 0.0, 1.0, 1.0, 1.0]


@pytest.mark.asyncio
async def test_business_probe_never_recovers_within_budget():
    checker = RecoveryChecker(
        FakeProm(),
        interval_s=0.001,
        max_wait_s=0.01,
        business_probes={"OrderBusinessDown": order_probe()},
        business_fetch=lambda probe: sample(False, "HTTP 502：依赖 ms-carts 不可用"),
    )

    result = await checker.wait_recovered("OrderBusinessDown")

    assert result.passed is False
    assert result.mode == "business_probe"
    assert "仍未满足" in result.reason or "仍未恢复" in result.reason
    assert result.samples and all(v == 0.0 for v in result.samples)


@pytest.mark.asyncio
async def test_business_probe_takes_precedence_over_promql():
    prom = FakeProm()
    checker = RecoveryChecker(
        prom,
        interval_s=0.001,
        max_wait_s=5,
        probes={"OrderBusinessDown": Probe("OrderBusinessDown", "up", 1, "at_least")},
        business_probes={"OrderBusinessDown": order_probe()},
        business_fetch=lambda probe: sample(True),
    )

    result = await checker.wait_recovered("OrderBusinessDown")

    assert result.mode == "business_probe"
    assert prom.calls == 0


# --------------------------------------------------------------------------
# 接口回归：业务失败不关单 / 人工修复不误记
# --------------------------------------------------------------------------

def _clear_caches() -> None:
    team_routes._cases.clear()
    locks = getattr(team_routes, "_execution_locks", None)
    if locks is not None:
        locks.clear()


class FakeOrchestrator:
    async def approve(self, case, *, approved_by, verification, note=""):
        from app import workflow

        case.verification = dict(verification)
        workflow.record(case, TeamStatus.CLOSING, actor=approved_by, action="verify",
                        detail=note or "验证通过，进入复盘关单", verification=verification)
        workflow.record(case, TeamStatus.CLOSED, actor=approved_by, action="close",
                        detail="复盘完成")
        return case


@pytest.fixture
def seeded(tmp_path):
    app = create_app()
    store = TicketStore(tmp_path)
    _clear_caches()
    case = team_routes.TeamCase(case_id="T-BIZ-001", alert="订单业务失败")
    case.status = TeamStatus.APPROVED
    case.diagnosis = {"root_cause": "ms-carts 停止"}
    case.remediation = {"summary": "重启 ms-carts", "steps": [{"action": "restart_container"}]}
    store.save(case)
    team_routes._remember(case)
    app.dependency_overrides[team_routes.get_store] = lambda: store
    app.dependency_overrides[team_routes.get_orchestrator] = lambda: FakeOrchestrator()
    yield TestClient(app), store
    _clear_caches()


def test_business_failure_keeps_ticket_open_even_if_command_succeeded(seeded, monkeypatch):
    client, store = seeded
    monkeypatch.setenv("RECOVERY_INTERVAL_S", "0.001")
    monkeypatch.setenv("RECOVERY_MAX_WAIT_S", "0.01")
    get_settings.cache_clear()
    monkeypatch.setattr(business_probe, "run_sample",
                        lambda probe: sample(False, "HTTP 502：依赖 ms-carts 不可用"))

    resp = client.post(
        "/api/team/T-BIZ-001/verification",
        json={"actor": "值班长", "auto_check": True,
              "alertname": "OrderBusinessDown", "passed": True},
    )

    assert resp.status_code == 409
    assert "自动恢复验证未通过" in resp.json()["detail"]
    assert store.load("T-BIZ-001").status is TeamStatus.APPROVED


def test_manual_close_needs_three_passes_and_stays_external_manual(seeded, monkeypatch):
    client, store = seeded
    monkeypatch.setenv("RECOVERY_INTERVAL_S", "0.001")
    get_settings.cache_clear()
    monkeypatch.setattr(business_probe, "run_sample", lambda probe: sample(True))

    resp = client.post(
        "/api/team/T-BIZ-001/verification",
        json={"actor": "值班长", "auto_check": True,
              "alertname": "OrderBusinessDown", "passed": True,
              "execution_source": "external_manual"},
    )

    assert resp.status_code == 200, resp.text
    saved = store.load("T-BIZ-001")
    assert saved.status is TeamStatus.CLOSED
    verification = next(
        t["verification"] for t in saved.transitions
        if t.get("verification", {}).get("auto_check")
    )
    assert verification["auto_check"]["attempts"] == 3
    assert verification["auto_check"]["mode"] == "business_probe"
    assert verification["execution_source"] == "external_manual"
    assert verification["confirmed_by"] == "值班长"
    assert not any(t.get("result", {}).get("command") for t in saved.transitions)


def test_platform_command_success_but_business_failure_keeps_verifying(seeded, monkeypatch):
    """命令成功只代表命令成功；业务探针不过，工单不能关。"""
    client, store = seeded
    case = store.load("T-BIZ-001")
    case.status = TeamStatus.AWAITING_APPROVAL
    case.alert_id = "a-biz-1"
    case.remediation = {
        "summary": "重启 ms-carts",
        "steps": [{"id": "S1", "title": "重启", "command": "docker restart ms-carts",
                   "risk": "medium"}],
    }
    store.save(case)
    team_routes._remember(case)

    monkeypatch.setattr(team_routes.alerts, "load_all", lambda: [{
        "id": "a-biz-1", "alertname": "OrderBusinessDown", "instance": "ms-orders:8084",
    }])
    monkeypatch.setattr(
        team_routes, "effective_switches",
        lambda: type("S", (), {"can_execute": True})(),
    )
    monkeypatch.setattr("app.preflight.check_static", lambda *a, **k: ("host-cloud-01", "ms-carts"))
    monkeypatch.setattr("app.preflight.check_dynamic", lambda *a, **k: None)
    monkeypatch.setattr("app.actions.execute", lambda *a, **k: {
        "id": "exec-1", "case_id": "T-BIZ-001", "action": "restart_container",
        "command": "docker restart ms-carts", "risk": "medium",
        "dry_run": False, "exit_code": 0, "stdout": "ms-carts", "stderr": "",
        "at": "2026-12-02T14:00:00+08:00",
    })

    async def _snapshot(alert_name, instance):
        return {"alertname": alert_name, "instance": instance}

    monkeypatch.setattr("app.evidence.snapshot", _snapshot)
    monkeypatch.setenv("RECOVERY_INTERVAL_S", "0.001")
    monkeypatch.setenv("RECOVERY_MAX_WAIT_S", "0.01")
    get_settings.cache_clear()
    monkeypatch.setattr(
        business_probe, "run_sample",
        lambda probe: sample(False, "HTTP 502：业务断言未通过"),
    )

    resp = client.post(
        "/api/team/T-BIZ-001/approve-execute",
        json={"actor": "值班长", "note": "执行重启"},
    )
    assert resp.status_code == 409
    assert "不一致" in resp.text

    resp = client.post(
        "/api/team/T-BIZ-001/approve-execute",
        json={"actor": "值班长", "note": "执行重启", "confirm_mismatch": True},
    )

    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["execution"]["exit_code"] == 0
    assert body["status"] == "verifying"
    assert body["auto_closed"] is False
    verdict = body["evidence"]["verdict"]
    assert verdict["passed"] is False
    assert verdict["mode"] == "business_probe"
    assert any("业务" in reason for reason in verdict["reasons"])
    assert "业务探针" in body["verification"]["basis"]