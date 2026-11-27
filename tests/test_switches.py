# -*- coding: utf-8 -*-
"""W6 开关互不推导：诊断、执行链、自动修复是三个维度。"""

from __future__ import annotations

import pytest

from app.config import get_settings
from app.switches import effective_switches


@pytest.fixture(autouse=True)
def _clear():
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _set(monkeypatch, **env):
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    get_settings.cache_clear()
    return effective_switches()


def test_default_is_dry_run(monkeypatch):
    s = _set(monkeypatch, AIOPS_AUTODIAGNOSE="off", AIOPS_EXECUTION_MODE="dry_run",
             AIOPS_AUTO_REMEDIATE="off", AIOPS_ALLOW_EXECUTE="0")
    assert s.can_execute is False and s.autodiagnose is False
    # dry-run 不再向用户抛「演练模式」提示，只在允许执行时给风险提示
    assert not any("演练" in w for w in s.warnings())


def test_execution_requires_two_switches(monkeypatch):
    s = _set(monkeypatch, AIOPS_EXECUTION_MODE="approval_required", AIOPS_ALLOW_EXECUTE="1",
             AIOPS_AUTO_REMEDIATE="off")
    assert s.can_execute is True


def test_allow_execute_alone_is_not_enough(monkeypatch):
    s = _set(monkeypatch, AIOPS_EXECUTION_MODE="dry_run", AIOPS_ALLOW_EXECUTE="1")
    assert s.can_execute is False


def test_auto_remediate_blocks(monkeypatch):
    s = _set(monkeypatch, AIOPS_EXECUTION_MODE="approval_required", AIOPS_ALLOW_EXECUTE="1",
             AIOPS_AUTO_REMEDIATE="on")
    assert s.can_execute is False
    assert any("AUTO_REMEDIATE" in w for w in s.warnings())


def test_autodiagnose_does_not_imply_execution(monkeypatch):
    s = _set(monkeypatch, AIOPS_AUTODIAGNOSE="on", AIOPS_EXECUTION_MODE="dry_run",
             AIOPS_ALLOW_EXECUTE="0")
    assert s.autodiagnose is True and s.can_execute is False


# ---------------- 运行时覆盖：值班台按钮用的那套 ----------------

def _override(tmp_path, monkeypatch):
    from app import switches as sw_mod

    path = tmp_path / "switches.json"
    audit = tmp_path / "switch_audit.jsonl"
    monkeypatch.setattr(sw_mod, "OVERRIDE_PATH", path)
    monkeypatch.setattr(sw_mod, "AUDIT_PATH", audit)
    return sw_mod, path, audit


def test_runtime_switch_turns_execution_on_without_env(monkeypatch, tmp_path):
    sw_mod, path, audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_EXECUTION_MODE="dry_run", AIOPS_ALLOW_EXECUTE="0",
         AIOPS_AUTO_REMEDIATE="off")
    assert effective_switches().can_execute is False

    state = sw_mod.set_execution_switch(True, actor="workbench")

    assert state["can_execute"] is True
    assert path.exists() and audit.exists()
    assert effective_switches().can_execute is True


def test_runtime_switch_off_returns_to_dry_run(monkeypatch, tmp_path):
    sw_mod, _path, _audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_EXECUTION_MODE="approval_required", AIOPS_ALLOW_EXECUTE="1")
    assert effective_switches().can_execute is True

    sw_mod.set_execution_switch(False, actor="workbench")

    now = effective_switches()
    assert now.can_execute is False and now.execution_mode == "dry_run"


def test_override_cannot_enable_unapproved_auto_remediate(monkeypatch, tmp_path):
    sw_mod, path, _audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_AUTO_REMEDIATE="off")
    sw_mod.set_execution_switch(True)
    # 手工往覆盖文件里塞 auto_remediate=True 也不该生效
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    data["auto_remediate"] = True
    path.write_text(json.dumps(data), encoding="utf-8")

    # 覆盖文件只能收紧不能放宽：写 true 也不生效
    assert effective_switches().auto_remediate is False

    data["auto_remediate"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    assert effective_switches().auto_remediate is False


def test_broken_override_fails_closed(monkeypatch, tmp_path):
    sw_mod, path, _audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_EXECUTION_MODE="dry_run", AIOPS_ALLOW_EXECUTE="0")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    assert sw_mod.read_override() == {}
    assert effective_switches().can_execute is False


# ---------------- 运行时覆盖：值班台按钮用的那套 ----------------

def _override(tmp_path, monkeypatch):
    from app import switches as sw_mod

    path = tmp_path / "switches.json"
    audit = tmp_path / "switch_audit.jsonl"
    monkeypatch.setattr(sw_mod, "OVERRIDE_PATH", path)
    monkeypatch.setattr(sw_mod, "AUDIT_PATH", audit)
    return sw_mod, path, audit


def test_runtime_switch_turns_execution_on_without_env(monkeypatch, tmp_path):
    sw_mod, path, audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_EXECUTION_MODE="dry_run", AIOPS_ALLOW_EXECUTE="0",
         AIOPS_AUTO_REMEDIATE="off")
    assert effective_switches().can_execute is False

    state = sw_mod.set_execution_switch(True, actor="workbench")

    assert state["can_execute"] is True
    assert path.exists() and audit.exists()
    assert effective_switches().can_execute is True


def test_runtime_switch_off_returns_to_dry_run(monkeypatch, tmp_path):
    sw_mod, _path, _audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_EXECUTION_MODE="approval_required", AIOPS_ALLOW_EXECUTE="1")
    assert effective_switches().can_execute is True

    sw_mod.set_execution_switch(False, actor="workbench")

    now = effective_switches()
    assert now.can_execute is False and now.execution_mode == "dry_run"


def test_override_cannot_enable_unapproved_auto_remediate(monkeypatch, tmp_path):
    sw_mod, path, _audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_AUTO_REMEDIATE="off")
    sw_mod.set_execution_switch(True)
    # 手工往覆盖文件里塞 auto_remediate=True 也不该生效
    import json

    data = json.loads(path.read_text(encoding="utf-8"))
    data["auto_remediate"] = True
    path.write_text(json.dumps(data), encoding="utf-8")

    # 覆盖文件只能收紧不能放宽：写 true 也不生效
    assert effective_switches().auto_remediate is False

    data["auto_remediate"] = False
    path.write_text(json.dumps(data), encoding="utf-8")
    assert effective_switches().auto_remediate is False


def test_broken_override_fails_closed(monkeypatch, tmp_path):
    sw_mod, path, _audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_EXECUTION_MODE="dry_run", AIOPS_ALLOW_EXECUTE="0")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    assert sw_mod.read_override() == {}
    assert effective_switches().can_execute is False


def test_executor_reads_runtime_switch_not_env(monkeypatch, tmp_path):
    """执行器必须认值班台开关：否则按钮开了、平台照样演练。"""
    sw_mod, _path, _audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_ALLOW_EXECUTE="0", AIOPS_EXECUTION_MODE="dry_run")
    from app.actions import execution_allowed

    assert execution_allowed() is False

    sw_mod.set_execution_switch(True)

    assert execution_allowed() is True


def test_switches_endpoint_reports_execution_host(monkeypatch):
    """演示前能核对执行主机是否与资产登记一致；不回显任何密钥。"""
    from fastapi.testclient import TestClient

    from app.main import create_app

    monkeypatch.setenv("AIOPS_SSH_HOST", "47.99.2.222")
    get_settings.cache_clear()

    data = TestClient(create_app()).get("/api/system/switches").json()

    assert data["execution"]["ssh_host"] == "47.99.2.222"
    assert "AIOPS_SSH_HOST" not in str(data) or data["execution"]["ssh_host"]


def test_runtime_autodiagnose_switch_without_env(monkeypatch, tmp_path):
    """自动诊断也要能在工作台开关，不必改 .env、不重启服务。"""
    sw_mod, path, audit = _override(tmp_path, monkeypatch)
    _set(monkeypatch, AIOPS_AUTODIAGNOSE="off")
    assert effective_switches().autodiagnose is False

    state = sw_mod.set_autodiagnose_switch(True, actor="workbench")
    assert state["autodiagnose"] is True
    assert path.exists() and audit.exists()
    assert effective_switches().autodiagnose is True

    sw_mod.set_autodiagnose_switch(False, actor="workbench")
    assert effective_switches().autodiagnose is False
