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