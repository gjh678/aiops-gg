"""模型档位、成本账本与系统状态接口。"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings
from app.cost_store import CostStore
from app.llm_runtime import reset_runtime
from app.main import create_app
from llm.base import (
    LLMBudgetExceeded,
    LLMNotConfigured,
    LLMProviderError,
    LLMRateLimited,
    Usage,
)
from llm.cost import CostLedger
from llm.errors import classify_llm_error
from llm.runtime import LLMRuntime


def make_runtime(tmp_path, monkeypatch, **env):
    monkeypatch.setenv("QWEN_API_KEY", "qwen-test")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "deepseek-test")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    settings = Settings(
        llm_provider="qwen",
        llm_model="qwen-plus",
        budget_usd_per_run=0.1,
        budget_usd_per_day=1.0,
    )
    return LLMRuntime(settings, cost_store=CostStore(tmp_path / "llm_calls.jsonl"))


def test_public_profiles_never_include_secret_env_names(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path, monkeypatch)
    profiles = runtime.public_profiles()
    assert any(p["id"] == "qwen-plus" and p["current"] for p in profiles)
    assert all("api_key_env" not in p for p in profiles)
    assert all("api_key_fallback" not in p for p in profiles)
    assert "qwen-test" not in json.dumps(profiles)


def test_switch_requires_provider_key(tmp_path, monkeypatch):
    runtime = make_runtime(tmp_path, monkeypatch)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    with pytest.raises(LLMNotConfigured):
        runtime.switch("deepseek-chat")
    assert runtime.current_profile().id == "qwen-plus"

    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test")
    status = runtime.switch("deepseek-chat")
    assert status["profile_id"] == "deepseek-chat"
    assert status["key_configured"] is True


def test_switch_is_persisted_across_runtime_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("QWEN_API_KEY", "qwen-test")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test")
    settings = Settings(llm_provider="qwen", llm_model="qwen-plus")
    state = tmp_path / "llm_profile.json"
    first = LLMRuntime(settings, state_path=state)
    first.switch("deepseek-chat")
    second = LLMRuntime(settings, state_path=state)
    assert second.current_profile().id == "deepseek-chat"


def test_dynamic_profile_can_be_switched_and_restored(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test")
    settings = Settings(llm_provider="qwen", llm_model="qwen-plus")
    state = tmp_path / "llm_profile.json"
    runtime = LLMRuntime(settings, state_path=state)
    profile = runtime.ensure_dynamic_profile(
        "deepseek",
        "deepseek-flash",
        label="DeepSeek V4 Flash",
        context_window=1000000,
    )
    runtime.switch(profile.id)
    restored = LLMRuntime(settings, state_path=state)
    assert restored.current_profile().id == "dyn:deepseek:deepseek-flash"
    assert restored.current_profile().model == "deepseek-flash"


def test_catalog_merges_discovered_models(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "ds-test")
    settings = Settings(llm_provider="deepseek", llm_model="deepseek-chat")
    runtime = LLMRuntime(settings)

    async def fake_discover(*, provider, base_url, api_key, timeout_s=10.0):
        if provider == "deepseek":
            return [{"provider": "deepseek", "model": "deepseek-flash", "label": "DeepSeek-V4.1-Flash", "source": "discovered"}], ""
        return [], ""

    monkeypatch.setattr("llm.runtime.discover_models", fake_discover)
    catalog = asyncio.run(runtime.catalog(force=True))
    deepseek = next(p for p in catalog["providers"] if p["provider"] == "deepseek")
    assert any(m["model"] == "deepseek-flash" for m in deepseek["models"])
    assert any(m["source"] == "curated" for m in deepseek["models"])


def test_cost_ledger_sink_persists_and_summarizes(tmp_path):
    store = CostStore(tmp_path / "cost.jsonl")
    ledger = CostLedger(
        sink=store.record,
        profile_id="qwen-plus",
        provider="qwen",
    )
    ledger.record("qwen-plus", Usage(prompt_tokens=1000, completion_tokens=500), tag="run:c1/diagnosis:step:1")
    ledger.record("qwen-plus", Usage(prompt_tokens=1000, completion_tokens=500), tag="run:c1/remediation:step:1")

    summary = store.summary(days=1)
    assert summary["calls"] == 2
    assert summary["total_tokens"] == 3000
    assert summary["by_model"]["qwen-plus"] > 0
    assert summary["by_role"]["diagnosis"] > 0
    assert summary["by_role"]["remediation"] > 0


def test_error_classification_distinguishes_quota_and_budget():
    quota = LLMProviderError("quota", status_code=402, code="quota_exhausted")
    assert classify_llm_error(quota)["code"] == "quota_exhausted"
    budget = LLMBudgetExceeded("超出预算")
    assert classify_llm_error(budget)["code"] == "platform_budget_exceeded"
    quota_429 = LLMRateLimited("quota", status_code=429, provider_code="insufficient_quota")
    assert classify_llm_error(quota_429)["code"] == "quota_exhausted"


def test_system_llm_and_cost_api(tmp_path, monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("LLM_PROVIDER", "qwen")
    monkeypatch.setenv("LLM_MODEL", "qwen-plus")
    monkeypatch.setenv("QWEN_API_KEY", "qwen-test")
    monkeypatch.setenv("COST_LOG_PATH", str(tmp_path / "cost.jsonl"))
    get_settings.cache_clear()
    reset_runtime()
    client = TestClient(create_app())
    headers = {"X-Access-Token": "test-token"}

    resp = client.get("/api/system/llm", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["profile_id"] == "qwen-plus"
    assert body["key_configured"] is True
    assert "api_key" not in json.dumps(body).lower()

    resp = client.get("/api/system/llm/profiles", headers=headers)
    assert resp.status_code == 200
    assert any(p["id"] == "qwen-plus" for p in resp.json()["profiles"])

    resp = client.get("/api/cost/summary?range=today", headers=headers)
    assert resp.status_code == 200
    assert resp.json()["summary"]["calls"] == 0
    get_settings.cache_clear()
    reset_runtime()
