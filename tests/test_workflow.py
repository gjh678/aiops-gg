# -*- coding: utf-8 -*-
"""审批执行状态机：迁移合法性、审计留痕、命令成功不等于关单。"""

from __future__ import annotations

import pytest

from app import workflow
from team.orchestrator import TeamCase, TeamStatus


def make_case(status: TeamStatus = TeamStatus.AWAITING_APPROVAL) -> TeamCase:
    case = TeamCase(case_id="T-TEST-001", alert="测试告警")
    case.status = status
    return case


def test_full_happy_path_records_every_transition():
    case = make_case()
    workflow.record(case, TeamStatus.APPROVED, actor="张三", action="approve", detail="同意执行")
    workflow.record(case, TeamStatus.EXECUTING, actor="张三", action="execute", detail="docker restart carts-db")
    workflow.record(case, TeamStatus.VERIFYING, actor="张三", action="execute",
                    detail="命令成功", result={"exit_code": 0, "command": "docker restart carts-db"})
    workflow.record(case, TeamStatus.CLOSING, actor="张三", action="verify",
                    detail="验证通过，进入复盘关单", verification={"error_rate": "0.2%"})
    workflow.record(case, TeamStatus.CLOSED, actor="张三", action="close")

    assert [t["to"] for t in case.transitions] == [
        "approved", "executing", "verifying", "closing", "closed",
    ]
    assert all(t["actor"] == "张三" for t in case.transitions)
    assert all(t["at"] for t in case.transitions)
    # 执行结果留在审计里，便于事后对账
    assert case.transitions[2]["result"]["exit_code"] == 0
    # 关单必须带验证依据
    assert case.transitions[3]["verification"]["error_rate"] == "0.2%"


def test_command_success_does_not_close_case():
    """命令返回 0 只能走到 pending verification，不能直接 closed。"""
    case = make_case()
    workflow.record(case, TeamStatus.APPROVED, actor="ops", action="approve")
    workflow.record(case, TeamStatus.EXECUTING, actor="ops", action="execute")
    workflow.record(case, TeamStatus.VERIFYING, actor="ops", action="execute",
                    result={"exit_code": 0})
    assert case.status is TeamStatus.VERIFYING

    # 直接跳到 closed 是非法的：必须经过 closing（复盘岗出报告）这一步
    with pytest.raises(workflow.TransitionError):
        workflow.record(case, TeamStatus.CLOSED, actor="ops", action="close")


def test_illegal_transitions_are_rejected():
    case = make_case()
    with pytest.raises(workflow.TransitionError):
        workflow.record(case, TeamStatus.CLOSING, actor="ops", action="close")
    with pytest.raises(workflow.TransitionError):
        workflow.record(case, TeamStatus.EXECUTING, actor="ops", action="execute")


def test_reject_and_cancel_are_terminal():
    for decision, target in (("rejected", TeamStatus.REJECTED), ("cancelled", TeamStatus.CANCELLED)):
        case = make_case()
        workflow.record(case, target, actor="ops", action=decision, detail="风险过高")
        assert case.status is target
        with pytest.raises(workflow.TransitionError):
            workflow.record(case, TeamStatus.APPROVED, actor="ops", action="approve")


def test_failed_can_retry_execution():
    case = make_case(TeamStatus.FAILED)
    workflow.record(case, TeamStatus.EXECUTING, actor="ops", action="execute", detail="重试")
    assert case.status is TeamStatus.EXECUTING
