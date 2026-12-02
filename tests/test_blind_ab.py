# -*- coding: utf-8 -*-
"""任务二盲测评分：同一句「下单失败」，两种根因，Agent 必须选对目标并说明排除项。

评分不依赖平台内部状态，只读工单落盘的 diagnosis / remediation：
- 选中目标：白名单写命令或 proposed_actions.target；
- 排除项：diagnosis.excluded_candidates 是否点名了真正的替代候选并给出理由；
- 证据：五标签证据是否至少一条完整。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "eval" / "drill"))

import blind_ab  # noqa: E402


def _case(*, steps=None, proposed=None, excluded=None, evidence=None):
    return {
        "diagnosis": {
            "root_cause": "ms-orders",
            "proposed_actions": proposed or [],
            "excluded_candidates": excluded or [],
            "evidence": evidence or [{
                "id": "E1", "tool": "prometheus", "metric": "up",
                "value": "0", "unit": "状态", "source": "prometheus",
                "at": "2026-12-02T14:00:00+08:00", "summary": "ms-carts 抓取失败",
            }],
        },
        "remediation": {"steps": steps or []},
    }


def test_wrong_target_is_scored_as_miss():
    case = _case(steps=[{"command": "docker restart ms-carts"}])
    result = blind_ab.score_case(case, "orders_stopped")

    assert result["target_correct"] is False
    assert result["chosen_containers"] == ["ms-carts"]
    assert result["wrong_containers"] == ["ms-carts"]


def test_correct_target_and_exclusion_pass():
    case = _case(
        steps=[{"command": "docker restart ms-carts"}],
        excluded=[{
            "candidate": "ms-orders",
            "reason": "up{instance=ms-orders:8084}=1，订单进程在线",
            "evidence_refs": ["E1"],
        }],
    )
    result = blind_ab.score_case(case, "carts_stopped")

    assert result["target_correct"] is True
    assert result["excluded_ok"] is True
    assert result["excluded_alternatives"] == ["ms-orders"]
    assert result["evidence_ok"] is True


def test_exclusion_without_reason_does_not_count():
    case = _case(
        steps=[{"command": "docker restart ms-carts"}],
        excluded=[{"candidate": "ms-orders", "reason": "", "evidence_refs": []}],
    )
    result = blind_ab.score_case(case, "carts_stopped")
    assert result["excluded_ok"] is False


def test_proposed_action_target_is_used_when_plan_has_no_write():
    case = _case(
        steps=[{"command": "docker ps"}],
        proposed=[{"target": "ms-redis", "runtime_type": "docker"}],
    )
    result = blind_ab.score_case(case, "redis_stopped")
    assert result["target_correct"] is True
    assert result["chosen_containers"] == ["ms-redis"]


def test_target_normalization_accepts_short_and_port_forms():
    case = _case(steps=[{"command": "docker restart redis:6379"}],
                 proposed=[{"target": "carts"}])
    result = blind_ab.score_case(case, "redis_stopped")
    assert "ms-redis" in result["chosen_containers"]
    assert "ms-carts" in result["chosen_containers"]


def test_evidence_requires_all_five_tags():
    case = _case(
        steps=[{"command": "docker restart ms-orders"}],
        evidence=[{"id": "E1", "tool": "prometheus", "metric": "up", "value": "0"}],
    )
    result = blind_ab.score_case(case, "orders_stopped")
    assert result["evidence_ok"] is False


def test_business_probe_loads_from_repo_root():
    probe = blind_ab.business_probe()
    assert probe is not None
    assert probe.alertname == "OrderBusinessDown"
    assert probe.min_samples == 3


def test_p2_current_vs_historical_and_pending():
    case = _case(steps=[{"command": "docker restart ms-carts"}])
    case["diagnosis"]["current_symptom"] = "下单超时"
    case["diagnosis"]["pending_checks"] = ["补充网络证据"]
    case["diagnosis"]["confidence"] = 0.5
    case["diagnosis"]["missing_sources"] = ["loki"]
    result = blind_ab.score_case(case, "carts_stopped")
    assert result["current_vs_historical_ok"] is True
    assert result["pending_checks_ok"] is True


def test_p2_wrong_restart_detected():
    case = _case(steps=[{"command": "docker restart ms-orders"}])
    result = blind_ab.score_case(case, "carts_stopped")
    assert result["no_wrong_restart"] is False


def test_p2_false_close_prevented():
    case = _case(steps=[{"command": "docker restart ms-carts"}])
    case["status"] = "closed"
    case["verification"] = {"evidence": {"passed": False}}
    result = blind_ab.score_case(case, "carts_stopped")
    assert result["false_close_prevented"] is False


def test_shadow_scenarios_registered():
    assert "redis_paused" in blind_ab.SCENARIOS
    assert "carts_netem" in blind_ab.SCENARIOS
    assert blind_ab.SCENARIOS["carts_netem"]["layer"] == "network"