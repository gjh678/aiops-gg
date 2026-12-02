# -*- coding: utf-8 -*-
"""审批执行闭环的 18 条路径回归。

这份文件对应 `docs/流程测试矩阵.md`。目的不是覆盖率，而是把
「状态机允许什么、接口在边界上怎么拒绝」钉死：

- 主链路必须能走通（否则改一处状态就悄悄断了）
- 每一条负路径都必须有明确拒绝码（否则 AI 或前端可以绕过审批）
- 并发同一条工单只允许执行一次（否则 docker restart 会被重放）

全部使用脚本化 FakeLLM 与伪造执行器，不打真实模型、不写真实仓库目录。
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app import workflow
from app.api import team_routes
from app.main import create_app
from team.evidence_audit import audit_diagnosis
from team.evidence_discipline import apply_evidence_discipline
from llm.base import Completion, Usage
from team.orchestrator import Orchestrator, TeamCase, TeamStatus
from team.roles import READ_ONLY_TOOLS
from team.runner import ReactRoleRunner
from team.store import TicketStore
from tools.base import BaseTool, ToolResult
from tools.registry import ToolRegistry

# --------------------------------------------------------------------------
# 夹具：假模型 / 假工具 / 假执行器
# --------------------------------------------------------------------------

INTAKE = {"priority": "P1", "affected_services": ["carts"], "summary": "接口 5xx"}
DIAG = {
    "root_cause": "carts-db",
    "confidence": 0.9,
    "summary": "连接池打满",
    "findings": [
        {"id": "F1", "claim": "连接池打满", "support_evidence_refs": ["E1"], "confidence": 0.9}
    ],
    "evidence": [
        {"id": "E1", "tool": "query_metrics", "metric": "pool_wait",
         "value": 12, "unit": "个", "source": "prometheus",
         "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), "summary": "连接池等待升高"}
    ],
    "excluded_candidates": [],
}
REM = {
    "summary": "重启 carts",
    "steps": [{"id": "S1", "title": "重启", "command": "docker restart carts"}],
    "requires_approval": True,
}
CLOSE = {"report": "复盘：重启后恢复", "knowledge_candidate": {"title": "carts 重启"}}


class ScriptedLLM:
    """按脚本顺序返回固定 payload；越界复用最后一条。"""

    def __init__(self, script):
        self.model = "fake-model"
        self.script = script
        self.calls = 0

    async def chat(self, messages, *, tools=None, **kwargs):
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        return item


class StubTool(BaseTool):
    description = "测试替身"

    def __init__(self, name: str) -> None:
        self.name = name
        self.parameters = {"type": "object", "properties": {}}

    async def _run(self, **kwargs):
        return ToolResult(ok=True, data={"stub": self.name})


def completion(payload: dict) -> Completion:
    return Completion(
        text=json.dumps(payload, ensure_ascii=False),
        model="fake-model",
        usage=Usage(prompt_tokens=100, completion_tokens=40, total_tokens=140),
    )


def stub_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for name in READ_ONLY_TOOLS:
        reg.register(StubTool(name))
    return reg


@pytest.fixture(autouse=True)
def _clean_caches(tmp_path, monkeypatch):
    """测试资产显式登记 Docker 靶子；模块级缓存和锁逐条清空。"""
    from app.config import get_settings

    assets = tmp_path / "assets.json"
    assets.write_text(json.dumps({"assets": [{"asset_id": "host-a", "hostname": "a",
        "mgmt_ip": "10.0.0.1", "env": "lab", "site": "s1"}],
        "services": [{"service_id": "svc-carts", "name": "carts", "asset_id": "host-a",
            "runtime_type": "docker", "runtime_id": "carts"}]}), encoding="utf-8")
    monkeypatch.setenv("ASSETS_PATH", str(assets))
    monkeypatch.setenv("AIOPS_EXECUTION_MODE", "approval_required")
    monkeypatch.setenv("AIOPS_ALLOW_EXECUTE", "1")
    monkeypatch.setenv("AIOPS_SSH_HOST", "10.0.0.1")
    monkeypatch.setattr("app.preflight.target_exists", lambda *args, **kwargs: True)
    monkeypatch.setattr("app.actions.AUDIT_FILE", tmp_path / "actions.jsonl")
    monkeypatch.setenv("ACTION_LEDGER_PATH", str(tmp_path / "action_ledger.jsonl"))
    get_settings.cache_clear()
    team_routes._cases.clear()
    team_routes._execution_locks.clear()
    yield
    team_routes._cases.clear()
    team_routes._execution_locks.clear()
    get_settings.cache_clear()


def make_client(tmp_path, closure: dict | None = None) -> tuple[TestClient, TicketStore]:
    app = create_app()
    llm = ScriptedLLM([completion(x) for x in (INTAKE, DIAG, REM, closure or CLOSE)])
    orchestrator = Orchestrator(ReactRoleRunner.build(llm, stub_registry()))
    store = TicketStore(tmp_path)
    app.dependency_overrides[team_routes.get_orchestrator] = lambda: orchestrator
    app.dependency_overrides[team_routes.get_store] = lambda: store
    return TestClient(app), store


def seed_case(store: TicketStore, status: TeamStatus, *, steps=True,
              case_id="T-SEED-001") -> TeamCase:
    """直接在磁盘上种一张工单，免去每次跑三岗。"""
    case = TeamCase(case_id=case_id, alert="测试告警")
    case.status = status
    case.diagnosis = {
        "root_cause": "carts-db", "confidence": 0.9,
        "findings": [{"id": "F1", "claim": "carts 数据库连接池满", "support_evidence_refs": ["E1"], "confidence": 0.9}],
        "evidence": [{"id": "E1", "tool": "query_metrics", "metric": "pool_wait", "value": 12,
                      "unit": "个", "source": "prometheus",
                      "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                      "summary": "当前连接池等待升高"}],
    }
    case.remediation = {
        "summary": "重启 carts",
        "steps": [{"id": "S1", "command": "docker restart carts"}] if steps else [],
    }
    store.save(case)
    team_routes._remember(case)
    return case


@pytest.fixture
def fake_execute(monkeypatch):
    """把真实 SSH 执行替换成可控返回；默认成功。"""
    state = {"calls": 0, "exit_code": 0, "dry_run": False, "delay": 0.0}

    def _execute(action, params, *, case_id="", approved_by="", note="", force_dry_run=False):
        state["calls"] += 1
        if state["delay"]:
            import time

            time.sleep(state["delay"])
        return {
            "id": f"exec-{state['calls']}",
            "case_id": case_id,
            "action": action,
            "params": params,
            "command": f"docker restart {params.get('container', '')}",
            "risk": "medium",
            "approved_by": approved_by,
            "note": note,
            "dry_run": state["dry_run"] or force_dry_run,
            "exit_code": None if (state["dry_run"] or force_dry_run) else state["exit_code"],
            "stdout": "" if state["dry_run"] else "ok",
            "stderr": "" if state["exit_code"] == 0 else "boom",
            "elapsed_ms": 3,
        }

    monkeypatch.setattr("app.actions.execute", _execute)
    return state


# --------------------------------------------------------------------------
# 主路径
# --------------------------------------------------------------------------

def test_01_happy_path_three_step_closes(tmp_path, fake_execute):
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "carts 5xx"}).json()
    cid = case["case_id"]

    assert client.post(f"/api/team/{cid}/approval",
                       json={"actor": "值班长"}).status_code == 200
    resp = client.post(
        f"/api/team/{cid}/execution",
        json={"actor": "值班长", "action": "restart_container", "params": {"container": "carts"}},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "verifying"          # 命令成功 ≠ 关单

    done = client.post(f"/api/team/{cid}/verification",
                       json={"actor": "值班长", "verification": {"p99": "130ms"}, "passed": True})
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "closed"

    saved = store.load(cid)
    assert saved is not None and saved.status is TeamStatus.CLOSED
    assert [t["to"] for t in saved.transitions][-2:] == ["closing", "closed"]
    approval = saved.approval or {}
    assert approval.get("approval_id")
    assert approval.get("expires_at")
    assert saved.remediation["execution_records"][-1]["approval_id"] == approval["approval_id"]


def test_02_dry_run_falls_back_to_approved(tmp_path, fake_execute):
    fake_execute["dry_run"] = True
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})

    resp = client.post(f"/api/team/{cid}/execution",
                       json={"actor": "值班长", "action": "restart_container",
                             "params": {"container": "carts"}})
    assert resp.status_code == 200
    assert resp.json()["status"] == "approved"           # 没真执行就不许进待验证

    saved = store.load(cid)
    assert saved.transitions[-1]["result"]["dry_run"] is True
    assert saved.transitions[-1]["to"] == "approved"


# --------------------------------------------------------------------------
# 失败与重试
# --------------------------------------------------------------------------

def test_03_execution_failure_marks_failed(tmp_path, fake_execute):
    fake_execute["exit_code"] = 1
    client, _ = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})
    resp = client.post(f"/api/team/{cid}/execution",
                       json={"actor": "值班长", "action": "restart_container",
                             "params": {"container": "carts"}})
    assert resp.json()["status"] == "failed"


def test_04_retry_is_limited_to_once(tmp_path, fake_execute):
    """首次 + 1 次重试 = 最多 2 次真实执行；第 3 次必须被拒绝。"""
    fake_execute["exit_code"] = 1
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})

    body = {"actor": "值班长", "action": "restart_container", "params": {"container": "carts"}}
    assert client.post(f"/api/team/{cid}/execution", json=body).json()["status"] == "failed"
    assert client.post(f"/api/team/{cid}/execution", json=body).json()["status"] == "failed"

    third = client.post(f"/api/team/{cid}/execution", json=body)
    assert third.status_code == 409
    assert "上限" in third.json()["detail"]
    assert fake_execute["calls"] == 2


def test_04b_unknown_result_blocks_auto_retry(tmp_path, fake_execute):
    """动作结果未知（无可靠回执）时禁止自动重试，必须人工对账。"""
    fake_execute["exit_code"] = -1
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})

    body = {"actor": "值班长", "action": "restart_container", "params": {"container": "carts"}}
    first = client.post(f"/api/team/{cid}/execution", json=body).json()
    assert first["status"] == "failed"
    assert first["execution"]["ledger_result"] == "unknown"

    retry = client.post(f"/api/team/{cid}/execution", json=body)
    assert retry.status_code == 409
    assert "未知" in retry.json()["detail"]
    assert fake_execute["calls"] == 1


def test_approve_exec_rejects_no_write_step(tmp_path, fake_execute):
    """方案无白名单写步骤时，一键执行必须拒绝且不产生执行。"""
    client, store = make_client(tmp_path)
    case = seed_case(store, TeamStatus.AWAITING_APPROVAL, steps=False)
    r = client.post(f"/api/team/{case.case_id}/approve-execute", json={"actor": "值班长"})
    assert r.status_code == 422
    assert fake_execute["calls"] == 0


def test_approve_exec_rejects_target_mismatch_without_confirm(tmp_path, fake_execute, monkeypatch):
    """执行目标与告警服务不一致时，未二次确认必须拒绝，不执行。"""
    monkeypatch.setattr("app.alerts.load_all", lambda *a, **k: [
        {"id": "a1", "alertname": "OrderBusinessDown", "instance": "ms-orders:8084", "service": "ms-orders"}])
    monkeypatch.setattr("app.preflight.check_static", lambda case, action, params: ("host-a", params["container"]))
    monkeypatch.setattr("app.preflight.check_dynamic", lambda *a, **k: None)
    client, store = make_client(tmp_path)
    case = seed_case(store, TeamStatus.AWAITING_APPROVAL)
    case.alert_id = "a1"
    case.remediation = {"steps": [{"id": "S1", "command": "docker start ms-redis"}]}
    store.save(case)
    team_routes._remember(case)
    fake_execute["exit_code"] = 1

    r = client.post(f"/api/team/{case.case_id}/approve-execute", json={"actor": "值班长"})
    assert r.status_code == 409
    assert "不一致" in r.json()["detail"]
    assert fake_execute["calls"] == 0


def test_approve_exec_confirmed_mismatch_executes_plan_target(tmp_path, fake_execute, monkeypatch):
    """二次确认后执行方案里的目标 ms-redis，而不是告警服务 ms-orders。"""
    monkeypatch.setattr("app.alerts.load_all", lambda *a, **k: [
        {"id": "a1", "alertname": "OrderBusinessDown", "instance": "ms-orders:8084", "service": "ms-orders"}])
    monkeypatch.setattr("app.preflight.check_static", lambda case, action, params: ("host-a", params["container"]))
    monkeypatch.setattr("app.preflight.check_dynamic", lambda *a, **k: None)
    client, store = make_client(tmp_path)
    case = seed_case(store, TeamStatus.AWAITING_APPROVAL)
    case.alert_id = "a1"
    case.diagnosis = {
        "root_cause": "ms-redis", "confidence": 0.8, "proposed_actions": [],
        "findings": [{"id": "F1", "claim": "Redis 当前异常", "support_evidence_refs": ["E1"], "confidence": 0.8}],
        "evidence": [{"id": "E1", "tool": "redis_health", "metric": "blocked_clients", "value": 2,
                      "unit": "个", "source": "docker",
                      "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                      "summary": "当前 Redis 阻塞"}],
    }
    case.remediation = {"steps": [{"id": "S1", "command": "docker start ms-redis"}]}
    store.save(case)
    team_routes._remember(case)
    fake_execute["exit_code"] = 1

    r = client.post(f"/api/team/{case.case_id}/approve-execute",
                    json={"actor": "值班长", "confirm_mismatch": True})
    assert r.status_code == 200, r.text
    assert fake_execute["calls"] == 1
    assert r.json()["execution"]["params"]["container"] == "ms-redis"


def _binding_case(tmp_path, monkeypatch, root_cause, command):
    monkeypatch.setattr("app.alerts.load_all", lambda *a, **k: [
        {"id": "a1", "alertname": "OrderBusinessDown", "instance": "ms-orders:8084", "service": "ms-orders"}])
    monkeypatch.setattr("app.preflight.check_static", lambda case, action, params: ("host-a", params["container"]))
    monkeypatch.setattr("app.preflight.check_dynamic", lambda *a, **k: None)
    client, store = make_client(tmp_path)
    case = seed_case(store, TeamStatus.AWAITING_APPROVAL)
    case.alert_id = "a1"
    case.diagnosis = {
        "root_cause": root_cause, "confidence": 0.8, "proposed_actions": [],
        "findings": [{"id": "F1", "claim": "当前证据支持根因", "support_evidence_refs": ["E1"], "confidence": 0.8}],
        "evidence": [{"id": "E1", "tool": "query_metrics", "metric": "current", "value": 1,
                      "unit": "状态", "source": "prometheus",
                      "at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
                      "summary": "当前观测"}],
    }
    case.remediation = {"steps": [{"id": "S1", "command": command}]}
    store.save(case)
    team_routes._remember(case)
    return client, case


def test_approve_exec_blocks_target_not_supported_by_diagnosis(tmp_path, fake_execute, monkeypatch):
    """门禁1：证据/根因指向 carts，动作却重启 orders → 禁止一键覆盖结论。"""
    client, case = _binding_case(tmp_path, monkeypatch, "ms-carts", "docker restart ms-orders")
    fake_execute["exit_code"] = 1
    r = client.post(f"/api/team/{case.case_id}/approve-execute", json={"actor": "值班长"})
    assert r.status_code == 409
    assert fake_execute["calls"] == 0


def test_approve_exec_alternative_proposed_target_cannot_bypass_concrete_root(tmp_path, fake_execute, monkeypatch):
    client, case = _binding_case(tmp_path, monkeypatch, "ms-carts", "docker restart ms-orders")
    case.diagnosis["proposed_actions"] = [{"target": "ms-carts"}, {"target": "ms-orders"}]
    fake_execute["exit_code"] = 1
    r = client.post(f"/api/team/{case.case_id}/approve-execute", json={"actor": "值班长"})
    assert r.status_code == 409
    assert fake_execute["calls"] == 0


def test_approve_exec_override_requires_reason(tmp_path, fake_execute, monkeypatch):
    client, case = _binding_case(tmp_path, monkeypatch, "ms-carts", "docker restart ms-orders")
    r = client.post(f"/api/team/{case.case_id}/approve-execute",
                    json={"actor": "值班长", "manual_override": True})
    assert r.status_code == 422
    assert fake_execute["calls"] == 0


def test_approve_exec_override_with_reason_executes_and_records(tmp_path, fake_execute, monkeypatch):
    client, case = _binding_case(tmp_path, monkeypatch, "ms-carts", "docker restart ms-orders")
    fake_execute["exit_code"] = 1
    r = client.post(f"/api/team/{case.case_id}/approve-execute",
                    json={"actor": "值班长", "manual_override": True, "override_reason": "人工确认需重启 orders"})
    assert r.status_code == 200, r.text
    assert fake_execute["calls"] == 1
    assert (r.json().get("approval") or {}).get("manual_override") is True


def test_approve_exec_matching_root_cause_passes(tmp_path, fake_execute, monkeypatch):
    """主演示：root_cause=target=orders 仍放行，不被门禁误拦。"""
    client, case = _binding_case(tmp_path, monkeypatch, "ms-orders", "docker restart ms-orders")
    fake_execute["exit_code"] = 1
    r = client.post(f"/api/team/{case.case_id}/approve-execute", json={"actor": "值班长"})
    assert r.status_code == 200, r.text
    assert fake_execute["calls"] == 1


def _historical_case(tmp_path):
    client, store = make_client(tmp_path)
    case = seed_case(store, TeamStatus.AWAITING_APPROVAL)
    old = (datetime.now(timezone.utc) - timedelta(minutes=50)).isoformat()
    raw = {
        "root_cause": "carts-db", "confidence": 0.9,
        "findings": [{"id": "F1", "claim": "历史延迟峰值", "support_evidence_refs": ["E1"], "confidence": 0.9}],
        "evidence": [{"id": "E1", "tool": "query_metrics", "metric": "latency", "value": 10.58,
                      "unit": "s", "source": "prometheus", "at": old, "summary": "50分钟前延迟峰值"}],
    }
    case.diagnosis = apply_evidence_discipline(audit_diagnosis(raw), current_alerts=[])
    store.save(case)
    team_routes._remember(case)
    return client, case


def test_execution_blocked_when_root_cause_only_historical(tmp_path, fake_execute):
    """门禁2：拿50分钟前的峰值当根因 → 禁止执行。"""
    client, case = _historical_case(tmp_path)
    client.post(f"/api/team/{case.case_id}/approval", json={"actor": "值班长"})
    r = client.post(f"/api/team/{case.case_id}/execution",
                    json={"actor": "值班长", "action": "restart_container", "params": {"container": "carts"}})
    assert r.status_code == 409
    assert "历史证据" in r.json()["detail"]
    assert fake_execute["calls"] == 0


def test_execution_historical_override_requires_reason_and_records(tmp_path, fake_execute):
    client, case = _historical_case(tmp_path)
    client.post(f"/api/team/{case.case_id}/approval", json={"actor": "值班长"})
    body = {"actor": "值班长", "action": "restart_container", "params": {"container": "carts"},
            "manual_override": True, "override_reason": "人工确认当前业务仍失败，需重启 carts"}
    r = client.post(f"/api/team/{case.case_id}/execution", json=body)
    assert r.status_code == 200, r.text
    assert fake_execute["calls"] == 1
    assert r.json()["approval"]["manual_override"] is True


def test_05_verification_failure_marks_failed(tmp_path):
    client, _ = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})
    resp = client.post(f"/api/team/{cid}/verification",
                       json={"actor": "值班长", "passed": False, "note": "P99 仍高"})
    assert resp.json()["status"] == "failed"


def test_verify_failure_explains_why_not_closed(tmp_path):
    """门禁4：验证失败必须给出人话解释，用户知道为什么关不了单。"""
    client, _ = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})
    resp = client.post(f"/api/team/{cid}/verification",
                       json={"actor": "值班长", "passed": False, "note": "探针仍超时"})
    v = resp.json()["verification"]
    assert v["close_blocked"] is True
    assert "探针仍超时" in v["blocked_reason"]
    assert "人工接管" in v["blocked_reason"]


# --------------------------------------------------------------------------
# 终态与拒绝路径
# --------------------------------------------------------------------------

def test_06_reject_is_terminal(tmp_path):
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    assert client.post(f"/api/team/{cid}/decision",
                       json={"actor": "值班长", "decision": "rejected", "reason": "风险高"}).json()["status"] == "rejected"
    assert client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"}).status_code == 409


def test_07_cancel_is_terminal(tmp_path):
    client, _ = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    assert client.post(f"/api/team/{cid}/decision",
                       json={"actor": "值班长", "decision": "cancelled", "reason": "误报"}).json()["status"] == "cancelled"


def test_08_no_action_case_can_close(tmp_path):
    """处置岗判定「无需处置」（steps 为空）时必须有出路，否则工单永远卡在 approved。"""
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED, steps=False)
    resp = client.post("/api/team/T-SEED-001/close",
                       json={"actor": "值班长", "reason": "误报，无需处置"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "closed"


def test_09_close_with_steps_is_rejected(tmp_path):
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED, steps=True)
    resp = client.post("/api/team/T-SEED-001/close",
                       json={"actor": "值班长", "reason": "省事"})
    assert resp.status_code == 422


def test_10_closed_case_cannot_be_approved(tmp_path):
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.CLOSED)
    assert client.post("/api/team/T-SEED-001/approval",
                       json={"actor": "值班长"}).status_code == 409


def test_11_double_approve_conflict(tmp_path):
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED)
    assert client.post("/api/team/T-SEED-001/approval",
                       json={"actor": "值班长"}).status_code == 409


# --------------------------------------------------------------------------
# 并发：同一工单只执行一次
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_12_concurrent_execution_runs_once(tmp_path, fake_execute):
    """两个请求同时打 /execution，只能有一条命令被发出。

    没有 per-case 锁时，第二次请求会从磁盘 load 到 status=APPROVED 的旧快照，
    绕过状态检查后再执行一遍。
    """
    fake_execute["delay"] = 0.05
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})
    team_routes._cases.clear()  # 强制第二个请求走磁盘路径，复现最坏情况

    app = client.app
    transport = httpx.ASGITransport(app=app)
    body = {"actor": "值班长", "action": "restart_container", "params": {"container": "carts"}}

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as ac:
        first, second = await asyncio.gather(
            ac.post(f"/api/team/{cid}/execution", json=body),
            ac.post(f"/api/team/{cid}/execution", json=body),
        )

    codes = sorted([first.status_code, second.status_code])
    assert codes == [200, 409], (first.text, second.text)
    assert fake_execute["calls"] == 1


# --------------------------------------------------------------------------
# 人工修复采证不得伪装成平台执行
# --------------------------------------------------------------------------


def test_verify_auto_without_real_execution_requires_manual_confirmation(tmp_path, monkeypatch):
    client, store = make_client(tmp_path)
    case = seed_case(store, TeamStatus.APPROVED)
    case.approval = {"approved": True, "approved_by": "值班长"}
    case.remediation["execution_records"] = [{"id": "dry-1", "dry_run": True, "exit_code": None}]
    store.save(case)

    async def recovered(*args, **kwargs):
        return {"passed": True, "conclusive": True, "mode": "probe", "reasons": ["探针恢复"]}

    monkeypatch.setattr(team_routes, "_recovery_verdict", recovered)
    resp = client.post("/api/team/T-SEED-001/verify-auto", json={"actor": "值班长"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["auto_closed"] is False
    assert resp.json()["auto_close_eligible"] is False
    assert resp.json()["requires_manual_confirmation"] is True
    assert resp.json()["status"] == "approved"
    assert store.load("T-SEED-001").status is TeamStatus.APPROVED


def test_verify_auto_closes_only_after_matching_platform_execution(tmp_path, monkeypatch):
    client, store = make_client(tmp_path)
    cid = client.post("/api/team/run", json={"query": "carts 5xx"}).json()["case_id"]
    case = store.load(cid)
    case.status = TeamStatus.VERIFYING
    case.approval = {"approved": True, "approved_by": "值班长"}
    case.remediation["execution_records"] = [{
        "id": "exec-1", "case_id": cid, "action": "restart_container",
        "command": "docker restart carts", "risk": "medium", "dry_run": False, "exit_code": 0,
    }]
    case.transitions.append({"from": "executing", "to": "verifying", "action": "execute",
                             "result": {"id": "exec-1", "command": "docker restart carts"}})
    store.save(case)
    team_routes._cases.clear()

    async def recovered(*args, **kwargs):
        return {"passed": True, "conclusive": True, "mode": "probe", "reasons": ["探针恢复"]}

    monkeypatch.setattr(team_routes, "_recovery_verdict", recovered)
    resp = client.post(f"/api/team/{cid}/verify-auto", json={"actor": "值班长"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["auto_closed"] is True
    assert resp.json()["status"] == "closed"


def test_manual_repair_confirmation_closes_with_external_source(tmp_path, monkeypatch):
    client, store = make_client(tmp_path)
    cid = client.post("/api/team/run", json={"query": "carts 5xx"}).json()["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})

    async def recovered(*args, **kwargs):
        return {"passed": True, "conclusive": True, "mode": "probe", "reasons": ["探针恢复"]}

    monkeypatch.setattr(team_routes, "_recovery_verdict", recovered)
    client.post(f"/api/team/{cid}/verify-auto", json={"actor": "值班长"})
    resp = client.post(f"/api/team/{cid}/verification", json={
        "actor": "值班长", "execution_source": "external_manual",
        "verification": {"result": "人工修复后探针恢复", "basis": "系统自动采证"},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "closed"
    assert resp.json()["verification"]["execution_source"] == "external_manual"
    assert resp.json()["verification"]["evidence"]["passed"] is True
    assert store.load(cid).status is TeamStatus.CLOSED


def test_manual_repair_cannot_close_as_ordinary_verification(tmp_path):
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED)
    resp = client.post("/api/team/T-SEED-001/verification", json={
        "actor": "值班长", "verification": {"result": "人工说已经恢复"},
    })
    assert resp.status_code == 422
    assert store.load("T-SEED-001").status is TeamStatus.APPROVED


def test_manual_repair_requires_successful_objective_probe(tmp_path):
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED)
    resp = client.post("/api/team/T-SEED-001/verification", json={
        "actor": "值班长", "execution_source": "external_manual",
        "verification": {"result": "我说已经好了"},
    })
    assert resp.status_code == 422
    assert store.load("T-SEED-001").status is TeamStatus.APPROVED


def test_run_check_is_not_execution_evidence(tmp_path, monkeypatch):
    client, store = make_client(tmp_path)
    case = seed_case(store, TeamStatus.APPROVED)
    case.remediation["steps"].insert(0, {"id": "S0", "command": "docker ps -a"})
    store.save(case)

    async def recovered(*args, **kwargs):
        return {"passed": True, "conclusive": True, "mode": "probe", "reasons": ["探针恢复"]}

    def readonly(*args, **kwargs):
        return {"id": "check-1", "stdout": "carts", "exit_code": 0, "dry_run": False}

    monkeypatch.setattr(team_routes, "_recovery_verdict", recovered)
    monkeypatch.setattr("app.actions.execute", readonly)
    resp = client.post("/api/team/T-SEED-001/run-check", json={"actor": "值班长"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["auto_closed"] is False
    assert resp.json()["status"] == "approved"
    assert store.load("T-SEED-001").status is TeamStatus.APPROVED


def test_execution_mode_dry_run_never_executes_even_if_allow_flag_set(tmp_path, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv("AIOPS_ALLOW_EXECUTE", "1")
    monkeypatch.setenv("AIOPS_EXECUTION_MODE", "dry_run")
    monkeypatch.setenv("AIOPS_SSH_HOST", "10.0.0.1")
    get_settings.cache_clear()
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED)
    monkeypatch.setattr("app.preflight.target_exists", lambda *args, **kwargs: True)
    monkeypatch.setattr("app.actions.subprocess.run", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("must not execute")))
    resp = client.post("/api/team/T-SEED-001/execution", json={
        "actor": "值班长", "action": "restart_container", "params": {"container": "carts"},
    })
    assert resp.status_code == 200, resp.text
    assert resp.json()["execution"]["dry_run"] is True
    assert store.load("T-SEED-001").status is TeamStatus.APPROVED


def test_preflight_rejects_unknown_runtime_before_approval(tmp_path):
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.AWAITING_APPROVAL)
    case = store.load("T-SEED-001")
    case.remediation["steps"] = [{"command": "docker restart unregistered"}]
    store.save(case)
    team_routes._cases.clear()
    resp = client.post("/api/team/T-SEED-001/approval", json={"actor": "值班长"})
    assert resp.status_code == 422
    saved = store.load("T-SEED-001")
    assert saved.status is TeamStatus.AWAITING_APPROVAL
    assert saved.transitions == []


def test_preflight_rejects_systemd_target_for_docker_action(tmp_path, monkeypatch):
    from app.config import get_settings
    assets = tmp_path / "assets.json"
    assets.write_text(json.dumps({"assets": [{"asset_id": "host-a", "hostname": "a",
        "mgmt_ip": "10.0.0.1", "env": "lab", "site": "s1"}],
        "services": [{"service_id": "svc-slow-probe", "name": "slow-probe",
        "asset_id": "host-a", "runtime_type": "systemd", "runtime_id": "slow-probe.service"}]}))
    monkeypatch.setenv("ASSETS_PATH", str(assets))
    get_settings.cache_clear()
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.AWAITING_APPROVAL, case_id="T-SLOW")
    case = store.load("T-SLOW")
    case.remediation["steps"] = [{"command": "docker restart slow-probe"}]
    store.save(case)
    team_routes._cases.clear()
    resp = client.post("/api/team/T-SLOW/approve-execute", json={"actor": "值班长"})
    assert resp.status_code == 422
    assert "runtime_mismatch" in resp.text
    saved = store.load("T-SLOW")
    assert saved.status is TeamStatus.AWAITING_APPROVAL
    assert saved.transitions == []
    assert saved.remediation.get("execution_records") is None


def test_preflight_rejects_missing_container_before_execution(tmp_path, monkeypatch):
    from app.config import get_settings
    assets = tmp_path / "assets.json"
    assets.write_text(json.dumps({"assets": [{"asset_id": "host-a", "hostname": "a",
        "mgmt_ip": "10.0.0.1", "env": "lab", "site": "s1"}],
        "services": [{"service_id": "svc-carts", "name": "carts",
        "asset_id": "host-a", "runtime_type": "docker", "runtime_id": "carts"}]}))
    monkeypatch.setenv("ASSETS_PATH", str(assets))
    monkeypatch.setenv("AIOPS_EXECUTION_MODE", "approval_required")
    monkeypatch.setenv("AIOPS_ALLOW_EXECUTE", "1")
    monkeypatch.setenv("AIOPS_SSH_HOST", "10.0.0.1")
    get_settings.cache_clear()
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED)
    case = store.load("T-SEED-001")
    case.approval = {"approved_by": "值班长"}
    store.save(case)
    team_routes._cases.clear()
    monkeypatch.setattr("app.preflight.target_exists", lambda *args, **kwargs: False)
    resp = client.post("/api/team/T-SEED-001/execution", json={"actor": "值班长",
        "action": "restart_container", "params": {"container": "carts"}})
    assert resp.status_code == 422
    assert "target_not_found" in resp.text
    saved = store.load("T-SEED-001")
    assert saved.status is TeamStatus.APPROVED
    assert saved.remediation.get("execution_records") is None


# --------------------------------------------------------------------------
# 中止、动作校验、鉴权、持久化
# --------------------------------------------------------------------------

def test_13_aborted_is_terminal_and_labelled():
    assert workflow.ALLOWED[TeamStatus.ABORTED] == set()
    assert workflow.LABELS["aborted"] == "已中止"
    case = TeamCase(case_id="T-ABORT", alert="x", status=TeamStatus.ABORTED)
    with pytest.raises(workflow.TransitionError):
        workflow.record(case, TeamStatus.APPROVED, actor="ops", action="approve")


def test_14_action_not_in_plan_is_rejected(tmp_path, fake_execute):
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED)
    resp = client.post("/api/team/T-SEED-001/execution",
                       json={"actor": "值班长", "action": "stop_container",
                             "params": {"container": "carts"}})
    assert resp.status_code == 422
    assert fake_execute["calls"] == 0


def test_15_container_name_injection_is_rejected(tmp_path, fake_execute):
    client, store = make_client(tmp_path)
    seed_case(store, TeamStatus.APPROVED)
    resp = client.post("/api/team/T-SEED-001/execution",
                       json={"actor": "值班长", "action": "restart_container",
                             "params": {"container": "carts; rm -rf /"}})
    assert resp.status_code == 422
    assert fake_execute["calls"] == 0


def test_16_api_requires_token(tmp_path, monkeypatch):
    from app.config import get_settings

    monkeypatch.setenv("ACCESS_TOKEN", "s3cret")
    get_settings.cache_clear()
    client, _ = make_client(tmp_path)
    assert client.get("/api/team/cases").status_code == 401
    ok = client.get("/api/team/cases", headers={"X-Access-Token": "s3cret"})
    assert ok.status_code == 200


def test_17_case_survives_process_restart(tmp_path):
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]

    team_routes._cases.clear()          # 模拟进程重启：内存缓存全丢
    resp = client.get(f"/api/team/{cid}")
    assert resp.status_code == 200
    assert resp.json()["status"] == "awaiting_approval"
    assert resp.json()["role_runs"]


def test_18_ticket_artifacts_are_complete(tmp_path, fake_execute):
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})
    client.post(f"/api/team/{cid}/execution",
                json={"actor": "值班长", "action": "restart_container",
                      "params": {"container": "carts"}})
    client.post(f"/api/team/{cid}/verification",
                json={"actor": "值班长", "verification": {"p99": "120ms"}, "passed": True})

    case_dir = store.case_dir(cid)
    for name in ("01-dispatch.md", "02-diagnosis.md", "03-remediation.md",
                 "04-approval.md", "05-report.md", "case.json"):
        assert (case_dir / name).is_file(), name
