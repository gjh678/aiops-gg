"""三岗 HTTP 接口：跑单、落盘、审批闸门。

用脚本化 FakeLLM + 依赖覆盖，不打真实模型、不写仓库目录。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.api import team_routes
from app.main import create_app
from llm.base import Completion, Usage
from team.orchestrator import Orchestrator
from team.roles import READ_ONLY_TOOLS
from team.runner import ReactRoleRunner
from team.store import TicketStore
from tools.base import BaseTool, ToolResult
from tools.registry import ToolRegistry


class ScriptedLLM:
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


def payload_completion(payload: dict) -> Completion:
    return Completion(
        text=json.dumps(payload, ensure_ascii=False),
        model="fake-model",
        usage=Usage(prompt_tokens=200, completion_tokens=60, total_tokens=260),
    )


def stub_registry() -> ToolRegistry:
    reg = ToolRegistry()
    for name in READ_ONLY_TOOLS:
        reg.register(StubTool(name))
    return reg


INTAKE = {"priority": "P1", "affected_services": ["catalogue"], "summary": "接口 5xx 抬头"}
DIAG = {
    "root_cause": "catalogue-db 连接池耗尽",
    "confidence": 0.86,
    "summary": "连接池打满",
    "findings": [
        {"id": "F1", "claim": "连接池耗尽", "support_evidence_refs": ["E1"], "confidence": 0.86}
    ],
    "evidence": [
        {"id": "E1", "tool": "query_metrics", "metric": "pool_wait",
         "value": 12, "unit": "个", "source": "prometheus",
         "at": "2026-11-04T15:40:00+08:00", "summary": "连接池等待升高"}
    ],
    "excluded_candidates": [
        {"candidate": "catalogue", "reason": "应用实例自身指标正常",
         "evidence_refs": ["E1"]}
    ],
}
REM = {"summary": "扩容连接池", "steps": [{"id": "S1", "title": "扩容连接池"}], "requires_approval": True}
CLOSE = {"report": "复盘：扩容后恢复", "knowledge_candidate": {"title": "连接池耗尽"}}


def make_client(tmp_path, script=None):
    app = create_app()
    llm = ScriptedLLM(script or [payload_completion(x) for x in (INTAKE, DIAG, REM, CLOSE)])
    orchestrator = Orchestrator(ReactRoleRunner.build(llm, stub_registry()))
    store = TicketStore(tmp_path)
    app.dependency_overrides[team_routes.get_orchestrator] = lambda: orchestrator
    app.dependency_overrides[team_routes.get_store] = lambda: store
    return TestClient(app), store


def test_run_creates_case_and_writes_ticket(tmp_path):
    client, store = make_client(tmp_path)
    resp = client.post("/api/team/run", json={"query": "catalogue 5xx"})
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["status"] == "awaiting_approval"
    assert data["priority"] == "P1"
    assert len(data["role_runs"]) == 3
    assert len(data["handoffs"]) == 3
    assert data["ticket_dir"]

    case_dir = store.case_dir(data["case_id"])
    assert (case_dir / "case.json").is_file()
    for name in ("01-dispatch.md", "02-diagnosis.md", "03-remediation.md"):
        assert (case_dir / name).is_file(), name
    assert not (case_dir / "05-report.md").exists()


def test_approve_closes_case_and_writes_report(tmp_path):
    client, store = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "catalogue 5xx"}).json()

    resp = client.post(
        f"/api/team/{case['case_id']}/approve",
        json={"approved_by": "值班长", "verification": {"result": "P99 回到 130ms"}},
    )
    assert resp.status_code == 200, resp.text
    closed = resp.json()
    assert closed["status"] == "closed"
    assert closed["closure"]["report"].startswith("复盘")
    assert len(closed["role_runs"]) == 4

    case_dir = store.case_dir(case["case_id"])
    assert (case_dir / "04-approval.md").is_file()
    assert (case_dir / "05-report.md").is_file()

    # 落盘后可重新读回，字段完整
    again = store.load(case["case_id"])
    assert again is not None
    assert again.status.value == "closed"
    assert len(again.role_runs) == 4
    assert again.handoffs[0].from_role.value == "review_dispatch"


def test_approve_rejects_case_not_awaiting(tmp_path):
    client, _ = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    client.post(
        f"/api/team/{case['case_id']}/approve",
        json={"approved_by": "值班长", "verification": {"result": "ok"}},
    )
    resp = client.post(
        f"/api/team/{case['case_id']}/approve",
        json={"approved_by": "值班长", "verification": {"result": "ok"}},
    )
    assert resp.status_code == 409


def test_approve_requires_verification(tmp_path):
    client, _ = make_client(tmp_path)
    case = client.post("/api/team/run", json={"query": "x"}).json()
    resp = client.post(
        f"/api/team/{case['case_id']}/approve",
        json={"approved_by": "值班长", "verification": {}},
    )
    assert resp.status_code == 422


def test_unknown_case_returns_404(tmp_path):
    client, _ = make_client(tmp_path)
    assert client.get("/api/team/NOPE").status_code == 404


def test_list_cases(tmp_path):
    client, _ = make_client(tmp_path)
    client.post("/api/team/run", json={"query": "x"})
    resp = client.get("/api/team/cases")
    assert resp.status_code == 200
    assert resp.json()["count"] == 1


def test_team_page_is_served(tmp_path):
    client, _ = make_client(tmp_path)
    resp = client.get("/team")
    assert resp.status_code == 200
    assert "三岗协同" in resp.text


def test_cases_limit_is_bounded(tmp_path):
    client, _ = make_client(tmp_path)
    assert client.get("/api/team/cases?limit=0").status_code == 422
    assert client.get("/api/team/cases?limit=1000").status_code == 422


FP_DIAG = {
    "root_cause": "none",
    "confidence": 0.95,
    "summary": "未发现故障：各项指标正常",
    "findings": [{"id": "F1", "claim": "CPU 8.7%，低于阈值",
                  "support_evidence_refs": ["E1"], "confidence": 0.95}],
    "evidence": [{
        "id": "E1", "tool": "query_prometheus", "metric": "node_cpu",
        "value": 8.7, "unit": "%", "source": "prometheus",
        "at": "2026-11-04T15:40:00+08:00", "summary": "CPU 使用率 8.7%",
    }],
    "excluded_candidates": [],
    "unverified": [],
}
FP_REM = {"summary": "无需处置", "steps": [], "requires_approval": False}
FP_CLOSE = {"report": "复盘：判定误报，未执行任何命令",
            "knowledge_candidate": {"title": "误报", "root_cause": "none",
                                    "evidence_refs": ["E1"]}}


def test_run_auto_closes_high_confidence_false_positive(tmp_path):
    client, store = make_client(
        tmp_path,
        script=[payload_completion(x) for x in (INTAKE, FP_DIAG, FP_REM, FP_CLOSE)],
    )
    resp = client.post("/api/team/run", json={"query": "CPU 使用率告警"})
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["status"] == "closed"
    assert data["diagnosis"]["auto_close"]["closed"] is True
    actions = [item["action"] for item in data["transitions"]]
    assert "auto_approve" in actions
    assert store.load(data["case_id"]).status.value == "closed"
