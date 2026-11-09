# -*- coding: utf-8 -*-
"""W6 审批绑定：执行人必须等于记录的审批人，不能靠请求体自证。"""

from __future__ import annotations

import types

import pytest
from fastapi import HTTPException

from app.api.team_routes import check_executor_binding
from team.orchestrator import TeamStatus


def _case(status, approval):
    return types.SimpleNamespace(status=status, approval=approval)


def test_same_actor_passes():
    check_executor_binding(_case(TeamStatus.APPROVED, {"approved_by": "will"}), "will")


def test_different_actor_rejected():
    with pytest.raises(HTTPException) as ei:
        check_executor_binding(_case(TeamStatus.APPROVED, {"approved_by": "will"}), "intruder")
    assert ei.value.status_code == 409 and "不一致" in ei.value.detail


def test_missing_approval_rejected():
    with pytest.raises(HTTPException) as ei:
        check_executor_binding(_case(TeamStatus.APPROVED, {}), "will")
    assert ei.value.status_code == 409 and "缺少审批" in ei.value.detail


def test_awaiting_approval_not_checked_here():
    check_executor_binding(_case(TeamStatus.AWAITING_APPROVAL, {}), "will")
