"""OpenAI 兼容协议客户端。

为什么不用各家 SDK：
- DeepSeek / 通义 / Moonshot / vLLM / Ollama 全都兼容 /v1/chat/completions；
- 一个 httpx 实现就能覆盖所有，依赖更少、行为更可控、也更容易做统一的重试与计费；
- 面试时能讲清"协议适配"和"SDK 封装"的区别。
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Sequence

import httpx

from llm.base import (
    Completion,
    LLMBadRequest,
    LLMNotConfigured,
    LLMRateLimited,
    LLMTimeout,
    Message,
    Usage,
)
from llm.cost import CostLedger, estimate_cost


class OpenAICompatibleClient:
    def __init__(
        self,
        *,
        model: str,
        api_key: str,
        base_url: str,
        timeout_s: float = 60.0,
        max_retries: int = 3,
        ledger: CostLedger | None = None,
        temperature: float = 0.0,
        max_tokens: int = 2048,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.model = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s
        self._max_retries = max_retries
        self._temperature = temperature
        self._max_tokens = max_tokens
        self._ledger = ledger or CostLedger()
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    # ---------- 生命周期 ----------

    async def __aenter__(self) -> "OpenAICompatibleClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    @property
    def ledger(self) -> CostLedger:
        return self._ledger

    # ---------- 主接口 ----------

    async def chat(
        self,
        messages: Sequence[Message],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        ledger_tag: str = "",
    ) -> Completion:
        if not self._api_key:
            raise LLMNotConfigured(
                "未配置 LLM_API_KEY：请复制 .env.example 为 .env 并填入 key。"
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [m.to_api() for m in messages],
            "temperature": self._temperature if temperature is None else temperature,
            "max_tokens": self._max_tokens if max_tokens is None else max_tokens,
        }
        if tools:
            payload["tools"] = tools

        # 调用前先过预算闸门：粗估 prompt + 满额输出，宁可保守
        approx_prompt = sum(len(m.content or "") for m in messages) // 4
        projected = estimate_cost(
            self.model,
            Usage(prompt_tokens=approx_prompt, completion_tokens=payload["max_tokens"]),
        )
        self._ledger.ensure_within_budget(projected_usd=projected)

        started = time.perf_counter()
        resp, attempts = await self._post_with_retry("/chat/completions", payload)
        latency_ms = (time.perf_counter() - started) * 1000

        data = resp.json()
        if not data.get("choices"):
            raise LLMBadRequest(f"响应缺少 choices 字段：{str(data)[:200]}")

        choice = data["choices"][0]
        message = choice.get("message") or {}
        usage = Usage.from_api(data.get("usage"))
        record = self._ledger.record(data.get("model") or self.model, usage, tag=ledger_tag)

        return Completion(
            text=message.get("content") or "",
            model=data.get("model") or self.model,
            usage=usage,
            finish_reason=choice.get("finish_reason"),
            tool_calls=message.get("tool_calls") or [],
            raw=data,
            latency_ms=round(latency_ms, 2),
            cost_usd=record.cost_usd,
            attempts=attempts,
        )

    # ---------- 内部 ----------

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self._base_url,
                timeout=httpx.Timeout(self._timeout_s),
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                transport=self._transport,
            )
        return self._client

    async def _post_with_retry(
        self, path: str, payload: dict[str, Any]
    ) -> tuple[httpx.Response, int]:
        client = await self._get_client()
        last_error: Exception | None = None

        for attempt in range(1, self._max_retries + 2):
            try:
                resp = await client.post(path, json=payload)
            except httpx.TimeoutException as exc:
                last_error = LLMTimeout(f"请求超时（{self._timeout_s}s）: {exc}")
            except httpx.TransportError as exc:
                last_error = LLMTimeout(f"传输错误: {exc}")
            else:
                if resp.status_code == 429:
                    retry_after = resp.headers.get("retry-after")
                    last_error = LLMRateLimited(
                        "触发限流（429）",
                        retry_after_s=float(retry_after) if retry_after else None,
                    )
                elif resp.status_code >= 500:
                    last_error = LLMTimeout(f"服务端错误 {resp.status_code}")
                elif resp.status_code >= 400:
                    # 4xx（除 429）重试没有意义，直接抛
                    raise LLMBadRequest(
                        f"请求被拒绝 {resp.status_code}: {resp.text[:300]}"
                    )
                else:
                    return resp, attempt

            if attempt > self._max_retries:
                break
            await asyncio.sleep(self._backoff(attempt, last_error))

        assert last_error is not None
        raise last_error

    @staticmethod
    def _backoff(attempt: int, error: Exception | None) -> float:
        """指数退避 + 抖动；限流时优先听服务端的 retry-after。"""
        if isinstance(error, LLMRateLimited) and error.retry_after_s:
            return min(error.retry_after_s, 30.0)
        base = 0.5 * (2 ** (attempt - 1))
        return min(base + random.uniform(0, 0.3), 30.0)
