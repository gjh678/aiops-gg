# -*- coding: utf-8 -*-
"""执行预检：云端靶场服务必须按登记身份可执行。

线上登记（2026-11-27 实查）：
- 微服务在 host-cloud-01（47.99.2.222），runtime_type=docker，runtime_id=ms-*；
- AIOPS_SSH_HOST 必须与该资产一致；127.0.0.1 不能再用来冒充任意主机。
"""

from __future__ import annotations

import pytest

from app.preflight import PreflightError, check_dynamic, check_static
from team.orchestrator import TeamCase


def _case() -> TeamCase:
    return TeamCase(case_id="T-PRE-001", alert="订单业务失败")


def test_cloud_bench_services_are_executable():
    asset_id, runtime_id = check_static(
        _case(), "restart_container", {"container": "ms-orders"}
    )
    assert asset_id == "host-cloud-01"
    assert runtime_id == "ms-orders"


@pytest.mark.parametrize("container", ["ms-frontend", "ms-carts", "ms-orders", "ms-redis"])
def test_all_bench_containers_are_registered(container):
    asset_id, runtime_id = check_static(
        _case(), "restart_container", {"container": container}
    )
    assert asset_id == "host-cloud-01"
    assert runtime_id == container


def test_loopback_ssh_host_does_not_match_registered_asset(monkeypatch):
    monkeypatch.setenv("AIOPS_SSH_HOST", "127.0.0.1")
    with pytest.raises(PreflightError) as exc:
        check_dynamic(_case(), "restart_container", {"container": "ms-orders"})
    assert exc.value.code == "runtime_mismatch"


def test_cloud_ssh_host_passes_when_container_exists(monkeypatch):
    monkeypatch.setenv("AIOPS_SSH_HOST", "47.99.2.222")
    monkeypatch.setattr("app.preflight.target_exists", lambda host, container: True)
    check_dynamic(_case(), "restart_container", {"container": "ms-orders"})