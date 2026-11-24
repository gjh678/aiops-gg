# -*- coding: utf-8 -*-
"""恢复验证：验症状，不验告警状态。

对应演练报告 P0-1：`sample_twice` 隔 15 秒采两次，而 `rate(...[2m])`
要 2 分钟、`increase(...[10m])` 要 10 分钟才变 resolved。
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from app import recovery
from app.api import team_routes
from app.main import create_app
from app.recovery import (
    Probe,
    RecoveryChecker,
    parse_max_range_seconds,
    recovery_budget_seconds,
    probe_catalog,
)
from team.orchestrator import Orchestrator, TeamStatus
from team.store import TicketStore


# --------------------------------------------------------------------------
# PromQL 窗口解析
# --------------------------------------------------------------------------

@pytest.mark.parametrize("expr,expected", [
    ("rate(node_cpu_seconds_total[2m])", 120),
    ("increase(node_vmstat_oom_kill[10m])", 600),
    ("avg_over_time(x[15m])", 900),
    ("up", 0),
    ("node_load5", 0),
    ("rate(a[1m]) + increase(b[1h])", 3600),
    ("rate(a[90s])", 90),
])
def test_parse_max_range_seconds(expr, expected):
    assert parse_max_range_seconds(expr) == expected


def test_recovery_budget_uses_rule_window_not_hardcoded_180s():
    """2 分钟窗口的预算约 4.5 分钟；10 分钟窗口的预算约 15 分钟。"""
    short = recovery_budget_seconds("rate(x[2m])", 120, 30)
    long = recovery_budget_seconds("increase(x[10m])", 120, 30)

    assert 300 <= short <= 400        # (120+120+30)*1.2 = 324
    assert 850 <= long <= 950         # (600+120+30)*1.2 = 900
    assert long > 2 * short


# --------------------------------------------------------------------------
# 探针表
# --------------------------------------------------------------------------

def test_probe_catalog_covers_drill_alerts():
    names = {p["alertname"] for p in probe_catalog()}
    for expected in (
        "CpuUsageHigh", "MemoryUsageHigh", "DiskUsageHigh", "LoadAverageHigh",
        "SwapUsageHigh", "IowaitHigh", "ContextSwitchHigh", "DiskUtilizationHigh",
        "ScrapeTargetSlow", "OOMKillDetected",
        "InstanceDown", "NodeExporterDown", "FilesystemReadOnly",
    ):
        assert expected in names, expected


def test_threshold_override_from_env(monkeypatch):
    monkeypatch.setenv("AIOPS_PROBE_OVERRIDES", '{"CpuUsageHigh":{"threshold":70}}')
    probes = recovery.load_overrides()
    assert probes["CpuUsageHigh"].threshold == 70
    # 没覆盖的保持原值
    assert probes["MemoryUsageHigh"].threshold == 90


def test_broken_override_json_is_ignored(monkeypatch):
    monkeypatch.setenv("AIOPS_PROBE_OVERRIDES", "{not json")
    probes = recovery.load_overrides()
    assert probes["CpuUsageHigh"].threshold == 80


# --------------------------------------------------------------------------
# 假 Prometheus
# --------------------------------------------------------------------------

class FakeProm:
    def __init__(self, values, *, alerts=None, rules=None):
        self.values = list(values)
        self.calls = 0
        self.queries = []
        self._alerts = alerts or []
        self._rules = rules or {"status": "success", "data": {"groups": []}}

    async def query(self, promql):
        self.queries.append(promql)
        value = self.values[min(self.calls, len(self.values) - 1)]
        self.calls += 1
        return {
            "status": "success",
            "data": {"result": [{"metric": {}, "value": [0, str(value)]}]},
        }

    async def alerts(self):
        return {"status": "success", "data": {"alerts": self._alerts}}

    async def rules(self):
        return self._rules


@pytest.fixture
def scoped_cpu_probe():
    return Probe(
        "CpuUsageHigh",
        '100 - avg(rate(node_cpu_seconds_total{instance="{instance}",mode="idle"}[1m])) * 100',
        80,
        min_samples=2,
        unit="%",
    )


@pytest.mark.asyncio
async def test_probe_passes_after_two_consecutive_good_samples(scoped_cpu_probe):
    client = FakeProm([95, 70, 65, 60])
    checker = RecoveryChecker(
        client, interval_s=0.001, max_wait_s=5,
        probes={"CpuUsageHigh": scoped_cpu_probe},
    )
    result = await checker.wait_recovered("CpuUsageHigh", instance="host-a:9100")

    assert result.passed is True
    assert result.mode == "probe"
    assert result.attempts >= 2          # 连续两次才算恢复
    assert result.observed < 80
    assert all('instance="host-a:9100"' in query for query in client.queries)


@pytest.mark.asyncio
async def test_probe_fails_when_symptom_never_recovers(scoped_cpu_probe):
    client = FakeProm([99, 99, 99, 99])
    checker = RecoveryChecker(
        client, interval_s=0.001, max_wait_s=0.05,
        probes={"CpuUsageHigh": scoped_cpu_probe},
    )
    result = await checker.wait_recovered("CpuUsageHigh", instance="host-a:9100")

    assert result.passed is False
    assert result.mode == "probe"
    assert "仍未满足" in result.reason


@pytest.mark.asyncio
async def test_single_spike_is_not_enough(scoped_cpu_probe):
    """一次采样好、下一次又坏，不能判恢复。"""
    client = FakeProm([70, 99, 70, 99])
    checker = RecoveryChecker(
        client, interval_s=0.001, max_wait_s=0.05,
        probes={"CpuUsageHigh": scoped_cpu_probe},
    )
    result = await checker.wait_recovered("CpuUsageHigh", instance="host-a:9100")
    assert result.passed is False


@pytest.mark.asyncio
async def test_missing_target_does_not_fall_back_to_alert_state(scoped_cpu_probe):
    client = FakeProm([1], alerts=[])
    checker = RecoveryChecker(client, probes={"CpuUsageHigh": scoped_cpu_probe})
    result = await checker.wait_recovered("CpuUsageHigh")

    assert result.passed is False
    assert result.mode == "unknown"
    assert client.calls == 0


@pytest.mark.asyncio
async def test_unscoped_probe_does_not_fall_back_to_alert_state():
    client = FakeProm([1], alerts=[])
    checker = RecoveryChecker(client, probes={"CpuUsageHigh": recovery.PROBES["CpuUsageHigh"]})
    result = await checker.wait_recovered("CpuUsageHigh", instance="host-a:9100")

    assert result.passed is False
    assert result.mode == "unknown"
    assert "范围化症状探针" in result.reason
    assert client.calls == 0


@pytest.mark.asyncio
async def test_unknown_alert_without_probe_or_rule_is_not_recovered():
    client = FakeProm([1], alerts=[], rules={"status": "success", "data": {"groups": []}})
    checker = RecoveryChecker(client, interval_s=0.001, max_wait_s=0.05)
    result = await checker.wait_recovered("NoSuchAlert", instance="host-a:9100")

    assert result.passed is False
    assert result.mode == "unknown"
    assert "范围化症状探针" in result.reason


# --------------------------------------------------------------------------
# 接口
# --------------------------------------------------------------------------

def test_probes_endpoint_lists_coverage():
    client = TestClient(create_app())
    resp = client.get("/api/recovery/probes")
    assert resp.status_code == 200
    assert resp.json()["count"] >= 20


def _clear_caches():
    """清掉模块级缓存；_execution_locks 只在流程加固版里存在，取不到就跳过。"""
    team_routes._cases.clear()
    locks = getattr(team_routes, "_execution_locks", None)
    if locks is not None:
        locks.clear()


class FakeOrchestrator:
    """只负责把工单从「已批准/待验证」推到 closed，不跑真实模型。"""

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
    case = team_routes.TeamCase(case_id="T-REC-001", alert="cpu high")
    case.status = TeamStatus.APPROVED
    case.diagnosis = {"root_cause": "stress-ng"}
    case.remediation = {"summary": "重启", "steps": []}
    store.save(case)
    team_routes._remember(case)
    app.dependency_overrides[team_routes.get_store] = lambda: store
    app.dependency_overrides[team_routes.get_orchestrator] = lambda: FakeOrchestrator()
    yield TestClient(app), store
    _clear_caches()


def test_verification_auto_check_closes_case_when_bound_symptom_recovers(seeded, monkeypatch):
    client, store = seeded

    async def recovered(*args, **kwargs):
        return {
            "passed": True, "conclusive": True, "mode": "probe",
            "alertname": "CpuUsageHigh", "instance": "host-a:9100",
            "checked_at": team_routes.workflow._now(), "reasons": ["探针恢复"],
        }

    monkeypatch.setattr(team_routes, "_alert_context", lambda case: ("CpuUsageHigh", "host-a:9100"))
    monkeypatch.setattr(team_routes, "_recovery_verdict", recovered)

    resp = client.post(
        "/api/team/T-REC-001/verification",
        json={"actor": "值班长", "auto_check": True, "alertname": "UntrustedRequestValue",
              "execution_source": "external_manual"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "closed"

    saved = store.load("T-REC-001")
    auto = next(
        t["verification"]["auto_check"]
        for t in saved.transitions
        if t.get("verification", {}).get("auto_check")
    )
    assert auto["passed"] is True and auto["mode"] == "probe"


def test_verification_auto_check_refuses_when_bound_symptom_still_bad(seeded, monkeypatch):
    client, store = seeded

    async def not_recovered(*args, **kwargs):
        return {
            "passed": False, "conclusive": False, "mode": "probe",
            "alertname": "CpuUsageHigh", "instance": "host-a:9100",
            "checked_at": team_routes.workflow._now(), "reasons": ["仍未满足恢复条件"],
        }

    monkeypatch.setattr(team_routes, "_alert_context", lambda case: ("CpuUsageHigh", "host-a:9100"))
    monkeypatch.setattr(team_routes, "_recovery_verdict", not_recovered)

    resp = client.post(
        "/api/team/T-REC-001/verification",
        json={"actor": "值班长", "auto_check": True, "alertname": "UntrustedRequestValue"},
    )
    assert resp.status_code == 409
    assert "自动恢复验证未通过" in resp.json()["detail"]
    assert store.load("T-REC-001").status is TeamStatus.APPROVED


# --------------------------------------------------------------------------
# 阈值来自规则，而不是写死
# --------------------------------------------------------------------------

@pytest.mark.parametrize("expr,expected", [
    ("100 * (x / y) > 5", ("below", 5.0)),
    ("100 * (x / y) >= 10", ("below", 10.0)),
    ("up < 1", ("at_least", 1.0)),
    ("max(scrape_duration_seconds) > 2.5", ("below", 2.5)),
    ("node_load5 > 4", ("below", 4.0)),
    ("increase(node_vmstat_oom_kill[10m]) > 0", ("below", 1.0)),
    ("sum(rate(x[5m]))", None),
])
def test_parse_rule_threshold(expr, expected):
    assert recovery.parse_rule_threshold(expr) == expected


@pytest.mark.asyncio
async def test_rule_threshold_overrides_probe_default():
    """规则写 >5%，探针默认 50% 时，10.3% 必须判「未恢复」。"""
    rules = {
        "status": "success",
        "data": {"groups": [{"rules": [{
            "name": "SwapUsageHigh", "type": "alerting",
            "query": "100 * (a / b) > 5", "duration": 0,
        }]}]},
    }
    probe = replace(recovery.PROBES["SwapUsageHigh"], promql="swap_usage{instance=\"{instance}\"}")
    client = FakeProm([10.3, 10.3], rules=rules)
    checker = RecoveryChecker(
        client, interval_s=0.001, max_wait_s=0.05,
        probes={"SwapUsageHigh": probe},
    )
    result = await checker.wait_recovered("SwapUsageHigh", instance="host-a:9100")

    assert result.passed is False
    assert result.threshold == 5.0        # 用的是规则阈值，不是 50
    assert all('instance="host-a:9100"' in query for query in client.queries)


@pytest.mark.asyncio
async def test_rule_threshold_still_recovers_when_below():
    rules = {
        "status": "success",
        "data": {"groups": [{"rules": [{
            "name": "SwapUsageHigh", "type": "alerting",
            "query": "100 * (a / b) > 5", "duration": 0,
        }]}]},
    }
    probe = replace(recovery.PROBES["SwapUsageHigh"], promql="swap_usage{instance=\"{instance}\"}")
    client = FakeProm([4.0, 3.9, 3.8], rules=rules)
    checker = RecoveryChecker(
        client, interval_s=0.001, max_wait_s=5,
        probes={"SwapUsageHigh": probe},
    )
    result = await checker.wait_recovered("SwapUsageHigh", instance="host-a:9100")

    assert result.passed is True
    assert result.threshold == 5.0
