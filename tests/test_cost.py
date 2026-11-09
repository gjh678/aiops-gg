"""成本记账面：计价、累计、预算闸门。"""

import pytest

from llm.base import LLMBudgetExceeded, Usage
from llm.cost import DEFAULT_PRICE, CostLedger, estimate_cost, price_for


def test_exact_price_match():
    price = price_for("deepseek-chat")
    assert price.input_per_1m == pytest.approx(0.27)
    assert price.output_per_1m == pytest.approx(1.10)


def test_prefix_price_match():
    """带日期后缀的模型名要能命中基础价。"""
    assert price_for("deepseek-chat-2026-09") == price_for("deepseek-chat")


def test_unknown_model_falls_back_to_conservative_price():
    assert price_for("some-unknown-model") == DEFAULT_PRICE


def test_estimate_cost_math():
    usage = Usage(prompt_tokens=1_000_000, completion_tokens=1_000_000)
    # deepseek-chat: 0.27 + 1.10
    assert estimate_cost("deepseek-chat", usage) == pytest.approx(1.37)


def test_estimate_cost_small_call():
    usage = Usage(prompt_tokens=1000, completion_tokens=500)
    expected = 1000 / 1e6 * 0.27 + 500 / 1e6 * 1.10
    assert estimate_cost("deepseek-chat", usage) == pytest.approx(expected)


def test_ledger_accumulates_across_models():
    ledger = CostLedger()
    ledger.record("deepseek-chat", Usage(prompt_tokens=1000, completion_tokens=500))
    ledger.record("gpt-4o-mini", Usage(prompt_tokens=2000, completion_tokens=1000))

    snap = ledger.snapshot()
    assert snap.calls == 2
    assert snap.prompt_tokens == 3000
    assert snap.completion_tokens == 1500
    assert set(snap.by_model) == {"deepseek-chat", "gpt-4o-mini"}
    assert snap.total_usd == pytest.approx(snap.by_model["deepseek-chat"] + snap.by_model["gpt-4o-mini"])


def test_run_budget_blocks_before_call():
    ledger = CostLedger(budget_per_run_usd=0.001)
    ledger.ensure_within_budget(0.0005)  # 没超
    with pytest.raises(LLMBudgetExceeded):
        ledger.ensure_within_budget(0.002)


def test_run_budget_counts_existing_spend():
    ledger = CostLedger(budget_per_run_usd=0.01)
    ledger.record("deepseek-chat", Usage(prompt_tokens=10_000, completion_tokens=5_000))
    with pytest.raises(LLMBudgetExceeded):
        ledger.ensure_within_budget(projected_usd=0.009)


def test_reset_run_keeps_daily_spend():
    ledger = CostLedger(budget_per_run_usd=1.0, budget_per_day_usd=1.0)
    ledger.record("deepseek-chat", Usage(prompt_tokens=1_000_000, completion_tokens=0))
    assert ledger.run_usd > 0
    day_before = ledger.day_usd

    ledger.reset_run()
    assert ledger.run_usd == 0.0
    assert ledger.day_usd == pytest.approx(day_before)


def test_records_are_auditable():
    ledger = CostLedger()
    ledger.record("qwen-plus", Usage(prompt_tokens=100, completion_tokens=50), tag="diagnose")
    rows = ledger.records()
    assert rows[0]["model"] == "qwen-plus"
    assert rows[0]["tag"] == "diagnose"
    assert rows[0]["cost_usd"] > 0


def test_default_run_budget_fits_a_real_three_role_case():
    """护栏不能把正常业务掐死。

    实测：一次三岗 + 16 次工具调用的诊断约 $0.06。单次上限若仍设 $0.05，
    诊断会在中途触发 LLMBudgetExceeded → 事件 failed（role_failed:diagnosis:budget），
    演示会随机失败。这里把"上限必须能覆盖一次完整诊断"钉成回归测试。
    """
    from app.config import get_settings

    get_settings.cache_clear()
    settings = get_settings()
    assert settings.budget_usd_per_run >= 0.08
    assert settings.budget_usd_per_run < settings.budget_usd_per_day
