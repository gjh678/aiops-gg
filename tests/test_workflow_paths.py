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

import httpx
import pytest
from fastapi.testclient import TestClient

from app import workflow
from app.api import team_routes
from app.main import create_app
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
DIAG = {"root_cause": "carts-db", "confidence": 0.9, "summary": "连接池打满"}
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
def _clean_caches():
    """模块级 _cases / 锁会跨测试污染，逐条清空。"""
    team_routes._cases.clear()
    team_routes._execution_locks.clear()
    yield
    team_routes._cases.clear()
    team_routes._execution_locks.clear()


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
    case.diagnosis = {"root_cause": "carts-db"}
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

    def _execute(action, params, *, case_id="", approved_by="", note=""):
        state["calls"] += 1
        if state["delay"]:
            import time

            time.sleep(state["delay"])
        return {
            "id": f"exec-{state['calls']}",
            "action": action,
            "params": params,
            "command": f"docker restart {params.get('container', '')}",
            "risk": "medium",
            "approved_by": approved_by,
            "note": note,
            "dry_run": state["dry_run"],
            "exit_code": None if state["dry_run"] else state["exit_code"],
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


def test_05_verification_failure_marks_failed(tmp_path):
    client, _ = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    cid = case["case_id"]
    client.post(f"/api/team/{cid}/approval", json={"actor": "值班长"})
    resp = client.post(f"/api/team/{cid}/verification",
                       json={"actor": "值班长", "passed": False, "note": "P99 仍高"})
    assert resp.json()["status"] == "failed"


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
