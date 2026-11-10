"""LLM 适配层：协议解析、重试策略、计费写入。

全部用 httpx.MockTransport，不打真实 API —— 这也是后面评测 harness 的做法。
"""

import httpx
import pytest

from llm.base import LLMBadRequest, LLMNotConfigured, LLMProviderError, LLMTimeout, Message, Usage
from llm.cost import CostLedger
from llm.errors import classify_llm_error
from llm.openai_compat import OpenAICompatibleClient


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    """把退避等待打成 no-op，否则测试要跑好几秒。"""

    async def _no_sleep(_seconds):
        return None

    monkeypatch.setattr("llm.openai_compat.asyncio.sleep", _no_sleep)


def ok_payload(text: str = "根因是 catalogue 服务 CPU 打满") -> dict:
    return {
        "id": "chatcmpl-test",
        "model": "deepseek-chat",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 60, "total_tokens": 180},
    }


def make_client(handler, *, api_key: str = "test-key", max_retries: int = 2, ledger=None, model="deepseek-chat"):
    return OpenAICompatibleClient(
        model=model,
        api_key=api_key,
        base_url="https://api.test/v1",
        timeout_s=5.0,
        max_retries=max_retries,
        ledger=ledger or CostLedger(),
        transport=httpx.MockTransport(handler),
    )


async def test_chat_success_parses_text_usage_and_cost():
    client = make_client(lambda req: httpx.Response(200, json=ok_payload()))

    comp = await client.chat([Message(role="user", content="诊断一下 CPU 打满")])

    assert comp.text.startswith("根因是")
    assert comp.usage.prompt_tokens == 120
    assert comp.usage.completion_tokens == 60
    assert comp.usage.total_tokens == 180
    assert comp.attempts == 1
    # 120/1e6*0.27 + 60/1e6*1.10
    assert comp.cost_usd == pytest.approx(120 / 1e6 * 0.27 + 60 / 1e6 * 1.10)
    assert comp.latency_ms >= 0


async def test_cost_is_written_into_ledger():
    ledger = CostLedger()
    client = make_client(lambda req: httpx.Response(200, json=ok_payload()), ledger=ledger)

    await client.chat([Message(role="user", content="x")], ledger_tag="test")
    await client.chat([Message(role="user", content="y")], ledger_tag="test")

    snap = ledger.snapshot()
    assert snap.calls == 2
    assert snap.prompt_tokens == 240
    assert snap.total_usd == pytest.approx(2 * (120 / 1e6 * 0.27 + 60 / 1e6 * 1.10))


async def test_retry_on_429_then_success():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"})
        return httpx.Response(200, json=ok_payload())

    client = make_client(handler, max_retries=2)
    comp = await client.chat([Message(role="user", content="x")])

    assert calls["n"] == 2
    assert comp.attempts == 2


async def test_retry_on_500_then_success():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, text="unavailable")
        return httpx.Response(200, json=ok_payload())

    client = make_client(handler, max_retries=3)
    comp = await client.chat([Message(role="user", content="x")])
    assert calls["n"] == 3
    assert comp.attempts == 3


async def test_4xx_is_not_retried():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(400, text="bad request")

    client = make_client(handler, max_retries=3)
    with pytest.raises(LLMBadRequest):
        await client.chat([Message(role="user", content="x")])
    assert calls["n"] == 1  # 关键：4xx 只打一次


async def test_402_maps_to_quota_exhausted():
    client = make_client(
        lambda req: httpx.Response(
            402,
            json={"error": {"message": "Insufficient balance", "code": "insufficient_quota"}},
        )
    )
    with pytest.raises(LLMProviderError) as exc_info:
        await client.chat([Message(role="user", content="x")])
    payload = classify_llm_error(exc_info.value)
    assert payload["code"] == "quota_exhausted"
    assert "余额" in payload["message"] or "额度" in payload["message"]


async def test_401_maps_to_auth_failed():
    client = make_client(
        lambda req: httpx.Response(
            401,
            json={"error": {"message": "Invalid API key", "code": "invalid_api_key"}},
        )
    )
    with pytest.raises(LLMProviderError) as exc_info:
        await client.chat([Message(role="user", content="x")])
    assert classify_llm_error(exc_info.value)["code"] == "auth_failed"


async def test_timeout_raises_after_retries_exhausted():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        raise httpx.ConnectTimeout("boom")

    client = make_client(handler, max_retries=1)
    with pytest.raises(LLMTimeout):
        await client.chat([Message(role="user", content="x")])
    assert calls["n"] == 2  # 1 次原始 + 1 次重试


async def test_missing_api_key_raises_before_any_http():
    def handler(request):  # pragma: no cover - 不应该被调用
        raise AssertionError("没有 key 时不应发请求")

    client = make_client(handler, api_key="")
    with pytest.raises(LLMNotConfigured):
        await client.chat([Message(role="user", content="x")])


async def test_budget_gate_blocks_call():
    ledger = CostLedger(budget_per_run_usd=0.0000001)
    client = make_client(lambda req: httpx.Response(200, json=ok_payload()), ledger=ledger)
    with pytest.raises(Exception) as exc_info:
        await client.chat([Message(role="user", content="x")])
    assert "预算" in str(exc_info.value)


async def test_message_serialization_includes_tool_fields():
    msg = Message(role="tool", content="ok", tool_call_id="call_1", name="query_metrics")
    payload = msg.to_api()
    assert payload["role"] == "tool"
    assert payload["tool_call_id"] == "call_1"
    assert payload["name"] == "query_metrics"


def test_usage_sum():
    a = Usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)
    b = Usage(prompt_tokens=1, completion_tokens=2, total_tokens=3)
    assert (a + b).total_tokens == 18
