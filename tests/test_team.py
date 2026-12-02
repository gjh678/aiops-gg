"""三岗协同：交接链、审批闸门、工具白名单、产出校验。

全部用脚本化 FakeLLM，不打真实 API、不花钱。
"""
from __future__ import annotations

import json

import pytest

from llm.base import Completion, Usage
from team.orchestrator import Orchestrator, RoleRequest, TeamStatus, _sanitize_blocked_remediation
from team.roles import READ_ONLY_TOOLS, Role, RolePhase
from team.runner import ReactRoleRunner, parse_payload, _infer_root_from_probe_detail, _infer_root_from_dependency_latency
from tools.base import BaseTool, ToolResult
from tools.registry import ToolRegistry, build_default_registry


class ScriptedLLM:
    """按顺序吐预设响应；脚本用完后重复最后一条。"""

    def __init__(self, script):
        self.model = "fake-model"
        self.script = script
        self.calls = 0

    async def chat(self, messages, *, tools=None, **kwargs):
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(item, BaseException):
            raise item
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
    "summary": "连接池等待队列打满",
    "findings": [
        {"id": "F1", "claim": "连接池耗尽", "support_evidence_refs": ["E1"], "confidence": 0.86}
    ],
    "evidence": [
        {"id": "E1", "tool": "query_metrics", "metric": "pool_wait",
         "value": 12, "unit": "个", "source": "prometheus",
         "at": "2026-11-04T15:40:00+08:00", "summary": "pool_wait 升高", "raw_ref": ""}
    ],
    "excluded_candidates": [
        {"candidate": "catalogue", "reason": "应用实例自监控正常，连接池等待集中在数据库侧",
         "evidence_refs": ["E1"]}
    ],
    "unverified": [],
}
REM = {
    "summary": "扩容连接池并观察 30 分钟",
    "steps": [
        {
            "id": "S1", "title": "扩容连接池", "action": "调整 max_pool_size",
            "command": "kubectl ...", "why": "E1", "expected": "等待队列回落",
            "rollback": "恢复原值", "risk": "low",
        }
    ],
    "approval_items": [
        {"id": "A1", "step_ref": "S1", "command": "kubectl ...",
         "impact": "连接短暂重连", "residual_risk": "低"}
    ],
    "followups": ["观察 30 分钟"],
    "excluded_actions": ["不重启数据库"],
    "requires_approval": True,
}
CLOSE = {
    "report": "复盘：连接池耗尽，已扩容并观察 30 分钟",
    "knowledge_candidate": {
        "title": "catalogue-db 连接池耗尽",
        "root_cause": "catalogue-db 连接池耗尽",
        "evidence_refs": ["E1"],
    },
}


async def test_full_team_flow_with_approval():
    llm = ScriptedLLM([payload_completion(x) for x in (INTAKE, DIAG, REM, CLOSE)])
    orchestrator = Orchestrator(ReactRoleRunner.build(llm, stub_registry()))

    case = await orchestrator.start("catalogue 服务 P99 从 120ms 涨到 2s")

    assert case.status is TeamStatus.AWAITING_APPROVAL
    assert case.priority == "P1"
    assert case.affected_services == ["catalogue"]
    assert case.diagnosis["root_cause"] == "catalogue-db 连接池耗尽"
    assert len(case.role_runs) == 3
    assert [(h.from_role, h.to_role) for h in case.handoffs] == [
        (Role.REVIEW_DISPATCH, Role.DIAGNOSIS),
        (Role.DIAGNOSIS, Role.REMEDIATION),
        (Role.REMEDIATION, Role.REVIEW_DISPATCH),
    ]
    # 停在审批：处置绝不自动执行
    assert case.approval == {}
    assert case.closure == {}

    case = await orchestrator.approve(
        case, approved_by="值班长", verification={"slo": "P99 回到 130ms"},
    )
    assert case.status is TeamStatus.CLOSED
    assert len(case.role_runs) == 4
    assert case.closure["report"].startswith("复盘")
    assert llm.calls == 4


def test_tool_whitelist_scoped_by_role():
    runner = ReactRoleRunner.build(ScriptedLLM([payload_completion({})]), stub_registry())
    diag = runner.agents[(Role.DIAGNOSIS, None)]
    intake = runner.agents[(Role.REVIEW_DISPATCH, RolePhase.INTAKE)]
    rem = runner.agents[(Role.REMEDIATION, None)]

    assert diag.registry.names() == sorted(READ_ONLY_TOOLS)
    assert intake.registry.names() == []
    assert rem.registry.names() == []


def test_missing_tool_fails_fast():
    with pytest.raises(ValueError, match="缺少只读工具"):
        ReactRoleRunner.build(ScriptedLLM([payload_completion({})]), ToolRegistry())


def test_default_registry_covers_whitelist():
    assert set(READ_ONLY_TOOLS) <= set(build_default_registry().names())


async def test_missing_payload_aborts_case():
    llm = ScriptedLLM([payload_completion(INTAKE), payload_completion({"summary": "没有根因"})])
    case = await Orchestrator(ReactRoleRunner.build(llm, stub_registry())).start("x")
    assert case.status is TeamStatus.ABORTED
    assert case.stop_reason.startswith("missing_payload")


async def test_approve_requires_awaiting_status():
    llm = ScriptedLLM([payload_completion(INTAKE), payload_completion({"summary": "没有根因"})])
    orchestrator = Orchestrator(ReactRoleRunner.build(llm, stub_registry()))
    case = await orchestrator.start("x")
    with pytest.raises(ValueError):
        await orchestrator.approve(case, approved_by="值班长", verification={"slo": "ok"})


def test_parse_payload_tolerates_fences_and_noise():
    assert parse_payload('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_payload('结论如下：{"a": 2} 以上。') == {"a": 2}
    assert parse_payload("不是 JSON") is None


async def test_runner_error_becomes_failed_result():
    """工具/模型抛异常不能把整单打成 500，要落成岗位失败。"""

    class BoomLLM:
        async def chat(self, *args, **kwargs):
            raise RuntimeError("boom")

    runner = ReactRoleRunner.build(BoomLLM(), stub_registry())
    result = await runner.run(
        RoleRequest(
            role=Role.DIAGNOSIS, phase=None, run_id="r1", parent_run_id=None,
            instruction="取证", alert="主机卡",
        )
    )
    assert result.ok is False
    assert result.stop_reason.startswith("runner_error:RuntimeError")


async def test_remediation_summary_falls_back_to_first_step():
    """处置岗没有 summary 字段时，用前几条步骤标题兜底。"""
    payload = {"steps": [{"id": "S1", "title": "扩容连接池"}, {"id": "S2", "title": "观察 30 分钟"}]}
    runner = ReactRoleRunner.build(ScriptedLLM([payload_completion(payload)]), stub_registry())
    result = await runner.run(
        RoleRequest(
            role=Role.REMEDIATION, phase=None, run_id="r2", parent_run_id=None,
            instruction="出方案", alert="主机卡",
        )
    )
    assert result.ok is True
    assert result.summary == "扩容连接池；观察 30 分钟"


async def test_empty_steps_allowed_when_no_action_needed():
    """诊断结论是无故障时，处置岗返回空 steps 属于合法结果，不能整单中止。"""
    no_fault = dict(DIAG, root_cause="none", summary="未发现故障，无需处置")
    rem = {"summary": "未发现故障，无需处置", "steps": [], "requires_approval": False}
    llm = ScriptedLLM([payload_completion(x) for x in (INTAKE, no_fault, rem, CLOSE)])
    case = await Orchestrator(ReactRoleRunner.build(llm, stub_registry())).start("主机疑似异常")

    assert case.status is TeamStatus.AWAITING_APPROVAL
    assert len(case.role_runs) == 3
    assert case.remediation["steps"] == []
    assert case.remediation["summary"].startswith("未发现故障")


async def test_failed_role_run_is_recorded_in_case():
    """岗失败也要把现场写进 role_runs，否则事后无法复盘。"""
    llm = ScriptedLLM([payload_completion(INTAKE), payload_completion({"summary": "没有根因"})])
    case = await Orchestrator(ReactRoleRunner.build(llm, stub_registry())).start("x")

    assert case.status is TeamStatus.ABORTED
    assert len(case.role_runs) == 2
    failed = case.role_runs[-1]
    assert failed.ok is False
    assert failed.payload["summary"] == "没有根因"


class _FakeRun:
    status = "max_steps"
    steps = []
    notes = []
    elapsed_ms = 1000.0
    total_tokens = 100
    total_cost_usd = 0.1
    model = "fake"
    error = {}


def _fake_result(raw: str):
    run = _FakeRun()
    run.diagnosis = type("D", (), {"raw_answer": raw})()
    return run


def test_partial_diagnosis_is_salvaged_on_max_steps():
    runner = ReactRoleRunner.build(ScriptedLLM([payload_completion({})]), stub_registry())
    request = RoleRequest(
        role=Role.DIAGNOSIS, phase=None, run_id="r1", parent_run_id=None,
        instruction="取证", alert="下单失败",
    )
    result = runner._partial_diagnosis(
        request,
        _fake_result('{"root_cause": "ms-orders", "confidence": 0.8, "summary": "支付超时"}'),
    )
    assert result is not None
    assert result.ok is True
    assert result.stop_reason == "partial:max_steps"
    assert result.payload["root_cause"] == "ms-orders"
    assert result.payload["partial"] is True
    assert result.payload["confidence"] <= 0.6
    assert result.payload["pending_checks"]


def test_partial_diagnosis_recovers_truncated_json():
    runner = ReactRoleRunner.build(ScriptedLLM([payload_completion({})]), stub_registry())
    request = RoleRequest(
        role=Role.DIAGNOSIS, phase=None, run_id="r1", parent_run_id=None,
        instruction="取证", alert="下单失败",
    )
    result = runner._partial_diagnosis(
        request,
        _fake_result('{"root_cause": "ms-redis", "summary": "Redis 暂停", "evidence": ['),
    )
    assert result is not None
    assert result.payload["root_cause"] == "ms-redis"
    assert result.payload["confidence"] <= 0.6


def test_blocked_remediation_strips_write_steps_but_keeps_audit():
    remediation = {
        "summary": "先核查再重启",
        "steps": [
            {"id": "S1", "command": "docker ps --filter name=ms-carts"},
            {"id": "S2", "command": "docker restart ms-carts"},
        ],
        "approval_items": [{"id": "A1", "step_ref": "S2", "command": "docker restart ms-carts"}],
        "requires_approval": True,
    }
    out = _sanitize_blocked_remediation(remediation, "证据不足，禁止写执行")
    assert len(out["steps"]) == 1
    assert out["steps"][0]["command"] == "docker ps --filter name=ms-carts"
    assert out["blocked_write_steps"][0]["command"] == "docker restart ms-carts"
    assert out["approval_items"] == []
    assert out["requires_approval"] is False
    assert "证据不足" in out["blocked_reason"]


def test_probe_detail_corrects_overconservative_unknown_root():
    alert = (
        "【告警】OrderBusinessDown（critical）\n实例：ms-orders:8084\n"
        "探针 URL：http://127.0.0.1:8084/shop/probe\n"
        "最近采样：HTTP 200，payment_status=timeout\n连续失败 8 次"
    )
    payload = {"root_cause": "证据不足，无法确定根因", "confidence": 0.28, "summary": "支付超时"}
    out = _infer_root_from_probe_detail(alert, payload)
    assert out["root_cause"] == "ms-orders"
    assert out["confidence"] >= 0.7
    assert "支付路径" in out["root_cause_hypothesis"]


def test_probe_detail_does_not_override_historical_only_query():
    alert = "历史巡检：1小时前 ms-orders 曾 payment_status=timeout，当前正常"
    payload = {"root_cause": "none", "confidence": 0.5, "summary": "当前正常"}
    out = _infer_root_from_probe_detail(alert, payload)
    assert out["root_cause"] == "none"


def test_dependency_latency_guard_prefers_slow_downstream():
    payload = {
        "root_cause": "ms-orders",
        "confidence": 0.55,
        "summary": "支付超时",
        "evidence": [
            {"metric": "ms_request_duration", "summary": "ms-carts 存在一条平均 2.14s 慢路径"},
            {"metric": "ms_request_duration", "summary": "ms-orders 各 handler 平均延迟均 <1s"},
        ],
    }
    out = _infer_root_from_dependency_latency(payload)
    assert out["root_cause"] == "ms-carts"
    assert out["confidence"] <= 0.6
    assert any("network_probe" in x for x in out["pending_checks"])
