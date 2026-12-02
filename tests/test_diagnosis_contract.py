# -*- coding: utf-8 -*-
"""诊断输出契约：必须留下「排除了哪些候选根因」的字段。

任务二是同症状不同根因盲测，评分不只看最终目标选对，
还要看 Agent 能否说明它为什么排除了另一种可能。
"""

from __future__ import annotations

from team.prompts import role_system_prompt
from team.roles import Role


def test_diagnosis_schema_declares_excluded_candidates():
    prompt = role_system_prompt(Role.DIAGNOSIS)
    assert "excluded_candidates" in prompt
    assert "排除" in prompt


def test_excluded_candidates_requires_evidence_refs():
    prompt = role_system_prompt(Role.DIAGNOSIS)
    assert "evidence_refs" in prompt
    assert "candidate" in prompt


def test_diagnosis_prompt_requires_stopped_containers_and_dependency_chain():
    prompt = role_system_prompt(Role.DIAGNOSIS)
    assert "not_running" in prompt
    assert "依赖链" in prompt


def test_diagnosis_prompt_has_current_evidence_priority_and_shadow_checklist():
    """P0-2：当前证据优先 + 影子根因清单，证据不足降置信度并输出待确认。"""
    prompt = role_system_prompt(Role.DIAGNOSIS)
    for field in ("current_symptom", "historical_only", "root_cause_hypotheses", "pending_checks"):
        assert field in prompt
    assert "当前" in prompt and "历史" in prompt
    assert "共享依赖" in prompt
    assert "冲突" in prompt
    assert "0.6" in prompt