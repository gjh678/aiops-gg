# -*- coding: utf-8 -*-
"""证据标签审计 + 高置信度误报自动关单。"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from llm.base import Completion, Usage
from team.evidence_audit import audit_diagnosis, false_positive_verdict
from team.orchestrator import Orchestrator, TeamStatus
from team.roles import READ_ONLY_TOOLS
from team.runner import ReactRoleRunner
from tools.base import BaseTool, ToolResult
from tools.registry import ToolRegistry


def test_unverified_root_cause_remains_a_hypothesis():
    result = audit_diagnosis({
        "root_cause": "端口冲突", "root_cause_hypothesis": "端口冲突",
        "observed_symptoms": ["探针不可达"], "open_questions": ["核对端口占用者"],
        "proposed_actions": [{"target": "slow-probe.service", "runtime_type": "systemd",
                              "preconditions": ["端口空闲"]}],
        "action_risks": ["公网暴露风险"], "evidence": [], "findings": [],
    })
    assert result["root_cause"] == "unknown"
    assert result["root_cause_hypothesis"] == "端口冲突"
    assert result["open_questions"] == ["核对端口占用者"]
    assert result["proposed_actions"][0]["runtime_type"] == "systemd"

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


FULL_EVIDENCE = {
    "id": "E1",
    "tool": "query_prometheus",
    "metric": "node_cpu_seconds_total",
    "value": 8.7,
    "unit": "%",
    "source": "prometheus",
    "at": "2026-11-04T15:40:00+08:00",
    "summary": "CPU 非空闲占比 8.7%",
    "raw_ref": "PromQL: 100 - avg(rate(node_cpu_seconds_total{mode=\"idle\"}[1m])) * 100",
}

INTAKE = {"priority": "P3", "affected_services": ["host:demo"], "summary": "疑似误报"}
DIAG_FP = {
    "root_cause": "none",
    "confidence": 0.95,
    "summary": "未发现故障：CPU、内存、磁盘均在阈值内",
    "findings": [
        {"id": "F1", "claim": "CPU 使用率 8.7%，远低于阈值 60%",
         "support_evidence_refs": ["E1"], "confidence": 0.95}
    ],
    "evidence": [FULL_EVIDENCE],
    "excluded_candidates": [],
    "unverified": [],
}
REM_FP = {
    "summary": "无需处置",
    "steps": [],
    "approval_items": [],
    "followups": ["无需跟进"],
    "excluded_actions": ["不做任何变更"],
    "requires_approval": False,
}
CLOSE_FP = {
    "report": "复盘：各项指标正常，判定误报，未执行任何命令",
    "knowledge_candidate": {"title": "误报：CPU 告警", "root_cause": "none",
                            "evidence_refs": ["E1"]},
}


def test_audit_fills_missing_tags_and_parses_value_unit():
    payload = {
        "root_cause": "none",
        "confidence": 0.95,
        "findings": [{"claim": "CPU 正常", "support_evidence_refs": ["E1"]}],
        "evidence": [
            {"id": "E1", "tool": "query_prometheus", "summary": "CPU 使用率 8.7%",
             "source": "prometheus", "at": "2026-11-04T15:40:00+08:00"}
        ],
    }
    out = audit_diagnosis(payload)
    ev = out["evidence"][0]
    assert ev["metric"] == "未知"
    assert ev["value"] == 8.7
    assert ev["unit"] == "%"
    assert ev["complete"] is False  # metric 仍缺，不能算完整
    assert out["evidence_quality"]["total"] == 1
    assert out["evidence_quality"]["complete_ratio"] == 0.0


def test_audit_marks_complete_when_all_tags_present():
    out = audit_diagnosis({
        "root_cause": "none",
        "confidence": 0.95,
        "findings": [{"claim": "CPU 正常", "support_evidence_refs": ["E1"]}],
        "evidence": [dict(FULL_EVIDENCE)],
    })
    assert out["evidence"][0]["complete"] is True
    assert out["evidence_quality"]["complete"] == 1
    assert out["evidence_quality"]["complete_ratio"] == 1.0
    assert out["findings"][0]["support_evidence_refs"] == ["E1"]


def test_audit_uses_observed_at_when_evidence_time_is_missing():
    stamp = "2026-11-29T13:05:00+08:00"
    out = audit_diagnosis({
        "root_cause": "none",
        "confidence": 0.95,
        "findings": [{"claim": "抓取正常", "support_evidence_refs": ["E1"]}],
        "evidence": [{
            "id": "E1", "tool": "query_metrics", "metric": "up",
            "value": 1, "unit": "状态", "source": "prometheus",
        }],
    }, observed_at=stamp)
    assert out["evidence"][0]["at"] == stamp
    assert out["evidence"][0]["complete"] is True
    assert out["evidence_quality"]["complete_ratio"] == 1.0


def test_finding_without_valid_ref_is_moved_to_unverified():
    out = audit_diagnosis({
        "root_cause": "none",
        "confidence": 0.95,
        "findings": [{"id": "F1", "claim": "数据库连接正常", "support_evidence_refs": ["E9"]}],
        "evidence": [dict(FULL_EVIDENCE)],
    })
    assert out["findings"] == []
    assert out["evidence_quality"]["dangling_refs"] == ["E9"]
    assert any("缺证据引用" in item for item in out["unverified"])


def test_timestamp_with_utc_clock_is_corrected():
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S") + "+08:00"
    out = audit_diagnosis({
        "root_cause": "none",
        "confidence": 0.95,
        "findings": [{"claim": "指标正常", "support_evidence_refs": ["E1"]}],
        "evidence": [{
            "id": "E1", "tool": "query_prometheus", "metric": "node_cpu",
            "value": 6.5, "unit": "%", "source": "prometheus", "at": stamp,
        }],
    })
    ev = out["evidence"][0]
    assert ev["timestamp_adjusted"] is True
    assert abs((datetime.fromisoformat(ev["at"]) - datetime.now(timezone.utc)).total_seconds()) < 120


def test_false_positive_verdict_requires_all_gates():
    good = audit_diagnosis(dict(DIAG_FP))
    verdict = false_positive_verdict(good, REM_FP, min_confidence=0.9)
    assert verdict["eligible"] is True
    assert verdict["reasons"] == []

    low = false_positive_verdict({**good, "confidence": 0.6}, REM_FP, 0.9)
    assert low["eligible"] is False
    assert any("置信度不足" in reason for reason in low["reasons"])

    with_steps = false_positive_verdict(good, {**REM_FP, "steps": [{"id": "S1"}]}, 0.9)
    assert with_steps["eligible"] is False

    no_evidence = false_positive_verdict(
        {**good, "evidence": [], "evidence_quality": {"total": 0, "findings_total": 0,
                                                      "findings_kept": 0, "dangling_refs": []}},
        REM_FP, 0.9,
    )
    assert no_evidence["eligible"] is False

    incomplete = audit_diagnosis({
        "root_cause": "none", "confidence": 0.95,
        "findings": [{"claim": "容器正常", "support_evidence_refs": ["E1"]}],
        "evidence": [{"id": "E1", "tool": "docker_ps", "summary": "没有异常容器"}],
    })
    assert false_positive_verdict(incomplete, REM_FP, 0.9)["eligible"] is False


async def test_orchestrator_auto_closes_high_confidence_false_positive():
    script = [payload_completion(x) for x in (INTAKE, DIAG_FP, REM_FP, CLOSE_FP)]
    orchestrator = Orchestrator(ReactRoleRunner.build(ScriptedLLM(script), stub_registry()))

    case = await orchestrator.start("CPU 使用率告警")
    assert case.status is TeamStatus.AWAITING_APPROVAL
    assert case.diagnosis["evidence_quality"]["complete"] == 1

    assert await orchestrator.auto_close_false_positive(case, min_confidence=0.9) is True
    assert case.status is TeamStatus.CLOSED
    assert case.approval["approved_by"] == "系统"
    assert any(t["action"] == "auto_approve" for t in case.transitions)
    assert case.closure["report"]
    chain = [t["to"] for t in case.transitions]
    assert "closing" in chain and "closed" in chain


async def test_orchestrator_does_not_auto_close_when_steps_exist():
    rem = {**REM_FP, "steps": [{"id": "S1", "title": "重启", "command": "docker restart demo"}]}
    script = [payload_completion(x) for x in (INTAKE, DIAG_FP, rem, CLOSE_FP)]
    orchestrator = Orchestrator(ReactRoleRunner.build(ScriptedLLM(script), stub_registry()))

    case = await orchestrator.start("CPU 使用率告警")
    assert await orchestrator.auto_close_false_positive(case, min_confidence=0.9) is False
    assert case.status is TeamStatus.AWAITING_APPROVAL


async def test_orchestrator_repairs_incomplete_diagnosis():
    incomplete = {
        "root_cause": "ms-carts",
        "confidence": 0.8,
        "summary": "ms-carts 探针失败",
        "findings": [],
        "evidence": [{"id": "E1", "tool": "query_metrics", "summary": "ms-carts up=0"}],
        "excluded_candidates": None,
    }
    repaired = {
        "root_cause": "ms-carts",
        "confidence": 0.9,
        "summary": "ms-carts 不可达，ms-orders 正常",
        "findings": [
            {"id": "F1", "claim": "ms-carts up=0", "support_evidence_refs": ["E1"], "confidence": 0.9}
        ],
        "evidence": [dict(FULL_EVIDENCE)],
        "excluded_candidates": [
            {"candidate": "ms-orders", "reason": "ms-orders 自身健康", "evidence_refs": ["E1"]}
        ],
    }
    rem = {"summary": "重启 ms-carts", "steps": [
        {"id": "S1", "title": "重启", "command": "docker restart ms-carts"}
    ], "requires_approval": True}
    script = [payload_completion(x) for x in (INTAKE, incomplete, repaired, rem)]
    orchestrator = Orchestrator(ReactRoleRunner.build(ScriptedLLM(script), stub_registry()))

    case = await orchestrator.start("订单业务异常")

    assert case.diagnosis["root_cause"] == "ms-carts"
    assert case.diagnosis["evidence_quality"]["complete"] == 1
    assert case.diagnosis["excluded_candidates"][0]["candidate"] == "ms-orders"
    assert any("契约修复" in note for note in case.role_runs[1].notes)
