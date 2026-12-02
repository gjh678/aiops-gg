# -*- coding: utf-8 -*-
"""任务一回归：动作账本持久化、审批绑定、中断对账、unknown 禁重试。

只读/写隔离的临时账本，不打真实 SSH、不动生产 ops/audit。
覆盖建设报告「动作账本与授权绑定」「失败安全与中断对账」两节的验收口径。
"""
from __future__ import annotations

import types

import pytest
from fastapi import HTTPException

from app import action_ledger as al
from app.api.team_routes import check_approval_binding
from app.config import get_settings
from team.orchestrator import TeamStatus


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("ACTION_LEDGER_PATH", str(tmp_path / "action_ledger.jsonl"))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _approval(actor: str = "值班长") -> dict:
    return al.new_approval(actor, "回归")


def _prepare(case_id: str = "C1", approval: dict | None = None) -> dict:
    return al.prepare(
        case_id=case_id, asset_id="host-cloud-01", environment="prod",
        target_id="ms-orders", action="restart_container",
        command="docker restart ms-orders", approval=approval or _approval(),
    )


# --------------------------------------------------------------------------
# 账本：执行前持久化 → 回执 → 中断对账
# --------------------------------------------------------------------------

def test_prepare_persists_pending_with_approval_binding():
    ap = _approval()
    ev = _prepare(approval=ap)
    assert ev["event"] == "prepared"
    assert ev["result"] == "pending"
    assert ev["approval_id"] == ap["approval_id"]
    assert ev["approved_by"] == "值班长"
    assert ev["expires_at"] == ap["expires_at"]
    assert ev["command_hash"] == al.command_hash("docker restart ms-orders")
    assert ev["target_id"] == "ms-orders"
    # 执行前就已落盘：即使此刻进程中断，prepared 事件仍在
    assert al._path().is_file()
    assert al.latest(ev["action_id"])["result"] == "pending"


def test_complete_success_records_receipt():
    ev = _prepare()
    al.complete(ev["action_id"], receipt={"exit_code": 0, "stdout": "ms-orders"}, result="success")
    state = al.latest(ev["action_id"])
    assert state["event"] == "completed"
    assert state["result"] == "success"
    assert state["execution_receipt"]["exit_code"] == 0
    assert not al.has_unknown("C1")


def test_complete_failed_records_receipt():
    ev = _prepare()
    al.complete(ev["action_id"], receipt={"exit_code": 1, "stderr": "boom"}, result="failed")
    state = al.latest(ev["action_id"])
    assert state["result"] == "failed"
    assert not al.has_unknown("C1")


def test_unknown_result_marks_case_and_blocks_retry():
    ev = _prepare()
    al.complete(ev["action_id"], receipt={}, result="unknown", unknown_reason="SSH 执行超时（30s）")
    state = al.latest(ev["action_id"])
    assert state["event"] == "unknown"
    assert state["result"] == "unknown"
    assert state["unknown_reason"]
    assert al.has_unknown("C1")


def test_reconcile_marks_only_pending_without_receipt():
    done = _prepare()
    al.complete(done["action_id"], receipt={"exit_code": 0}, result="success")
    interrupted = _prepare()  # 发出后中断，没有 complete

    unknown = al.reconcile_on_startup()

    assert [u["action_id"] for u in unknown] == [interrupted["action_id"]]
    assert al.latest(done["action_id"])["result"] == "success"
    assert al.latest(interrupted["action_id"])["result"] == "unknown"
    assert al.latest(interrupted["action_id"])["unknown_reason"] == "interrupted_before_receipt"
    assert al.has_unknown("C1")


def test_reconcile_is_idempotent():
    ev = _prepare()
    assert len(al.reconcile_on_startup()) == 1
    # 已标记 unknown 的动作不应被再次对账成新事件
    assert al.reconcile_on_startup() == []
    assert al.latest(ev["action_id"])["result"] == "unknown"


def test_list_actions_filters_by_case():
    a = _prepare("C1")
    b = _prepare("C2")
    only_c1 = al.list_actions(case_id="C1")
    assert [s["action_id"] for s in only_c1] == [a["action_id"]]
    assert b["action_id"] not in [s["action_id"] for s in only_c1]


# --------------------------------------------------------------------------
# 审批绑定：approval_id + 有效期 + 执行人一致
# --------------------------------------------------------------------------

def test_new_approval_has_id_and_expiry():
    ap = _approval()
    assert ap["approved"] is True
    assert ap["approval_id"]
    assert ap["expires_at"]
    assert not al.approval_expired(ap)


def test_approval_expired_detection():
    assert al.approval_expired({"expires_at": "2000-01-01T00:00:00+08:00"})
    assert al.approval_expired({"expires_at": "not-a-date"})
    assert not al.approval_expired({})  # 无有效期字段不判过期（由绑定校验兜底）


def _case(approval: dict):
    return types.SimpleNamespace(status=TeamStatus.APPROVED, approval=approval)


def test_binding_passes_for_matching_valid_approval():
    check_approval_binding(_case(_approval("值班长")), "值班长")


def test_binding_rejects_executor_mismatch():
    with pytest.raises(HTTPException) as ei:
        check_approval_binding(_case(_approval("值班长")), "intruder")
    assert ei.value.status_code == 409 and "不一致" in ei.value.detail


def test_binding_rejects_missing_approval_id():
    ap = _approval()
    ap.pop("approval_id")
    with pytest.raises(HTTPException) as ei:
        check_approval_binding(_case(ap), "值班长")
    assert ei.value.status_code == 409 and "approval_id" in ei.value.detail


def test_binding_rejects_expired_approval():
    ap = _approval()
    ap["expires_at"] = "2000-01-01T00:00:00+08:00"
    with pytest.raises(HTTPException) as ei:
        check_approval_binding(_case(ap), "值班长")
    assert ei.value.status_code == 409 and "过期" in ei.value.detail


def test_binding_rejects_unapproved_case():
    with pytest.raises(HTTPException) as ei:
        check_approval_binding(_case({}), "值班长")
    assert ei.value.status_code == 409 and "缺少审批" in ei.value.detail