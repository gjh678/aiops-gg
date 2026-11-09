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
    assert any("演练" in w for w in s.warnings())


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
