"""OpenAI 兼容协议客户端。

为什么不用各家 SDK：
- DeepSeek / 通义 / Moonshot / vLLM / Ollama 全都兼容 /v1/chat/completions；
- 一个 httpx 实现就能覆盖所有，依赖更少、行为更可控、也更容易做统一的重试与计费；
- 面试时能讲清"协议适配"和"SDK 封装"的区别。
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from typing import Any, AsyncIterator, Callable, Sequence

import httpx

from llm.base import (
    Completion,
    LLMBadRequest,
    LLMNotConfigured,
    LLMProviderError,
    LLMError,
    LLMRateLimited,
    LLMTimeout,
    Message,
    StreamChunk,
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
        on_error: Callable[[Exception], None] | None = None,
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
        self._on_error = on_error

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
        try:
            resp, attempts = await self._post_with_retry("/chat/completions", payload)
        except LLMError as exc:
            if self._on_error is not None:
                try:
                    self._on_error(exc)
                except Exception:  # noqa: BLE001 - 观察者异常不能影响主调用
                    pass
            raise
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

    async def stream_chat(
        self,
        messages: Sequence[Message],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        ledger_tag: str = "",
    ) -> AsyncIterator[StreamChunk]:
        """OpenAI 兼容的 SSE 流式调用；不支持的 provider 由上层回退到 chat。"""
        if not self._api_key:
            raise LLMNotConfigured(
                "未配置 LLM_API_KEY：请复制 .env.example 为 .env 并填入 key。"
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [m.to_api() for m in messages],
            "temperature": self._temperature if temperature is None else temperature,
            "max_tokens": self._max_tokens if max_tokens is None else max_tokens,
            "stream": True,
        }
        approx_prompt = sum(len(m.content or "") for m in messages) // 4
        projected = estimate_cost(
            self.model,
            Usage(prompt_tokens=approx_prompt, completion_tokens=payload["max_tokens"]),
        )
        self._ledger.ensure_within_budget(projected_usd=projected)

        client = await self._get_client()
        usage = Usage()
        model = self.model
        try:
            async with client.stream("POST", "/chat/completions", json=payload) as resp:
                if resp.status_code >= 400:
                    await resp.aread()
                    raise self._response_error(resp)
                async for line in resp.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        break
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if event.get("usage"):
                        usage = Usage.from_api(event["usage"])
                    model = event.get("model") or model
                    for choice in event.get("choices") or []:
                        delta = choice.get("delta") or {}
                        content = delta.get("content") or ""
                        finish = choice.get("finish_reason")
                        if content:
                            yield StreamChunk(text=content, model=model)
                        if finish:
                            yield StreamChunk(model=model, finish_reason=finish)
        except LLMError:
            raise
        except httpx.TimeoutException as exc:
            raise LLMTimeout(f"流式请求超时（{self._timeout_s}s）: {exc}") from exc
        except httpx.TransportError as exc:
            raise LLMTimeout(f"流式传输错误: {exc}") from exc

        record = self._ledger.record(model, usage, tag=ledger_tag)
        yield StreamChunk(
            model=model,
            usage=usage,
            finish_reason="stop",
            cost_usd=record.cost_usd,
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
                last_error = LLMTimeout(
                    f"请求超时（{self._timeout_s}s）: {exc}",
                    code="upstream_timeout",
                )
            except httpx.TransportError as exc:
                last_error = LLMTimeout(f"传输错误: {exc}", code="upstream_timeout")
            else:
                if resp.status_code == 429:
                    retry_after = resp.headers.get("retry-after")
                    err_code, err_message = self._error_fields(resp)
                    last_error = LLMRateLimited(
                        f"触发限流（429）: {err_message}" if err_message else "触发限流（429）",
                        retry_after_s=float(retry_after) if retry_after else None,
                        provider_code=err_code,
                    )
                elif resp.status_code >= 500:
                    err_code, err_message = self._error_fields(resp)
                    last_error = LLMTimeout(
                        f"服务端错误 {resp.status_code}: {err_message}",
                        code="upstream_error",
                    )
                    last_error.provider_code = err_code
                elif resp.status_code >= 400:
                    # 4xx（除 429）重试没有意义，直接抛
                    raise self._response_error(resp)
                else:
                    return resp, attempt

            if attempt > self._max_retries:
                break
            await asyncio.sleep(self._backoff(attempt, last_error))

        assert last_error is not None
        raise last_error

    @staticmethod
    def _error_fields(resp: httpx.Response) -> tuple[str, str]:
        """从 OpenAI 兼容错误体里取 code/message；取不到就退化为文本。"""
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001 - provider 可能返回纯文本/HTML
            return "", resp.text[:300]
        if not isinstance(data, dict):
            return "", str(data)[:300]
        err = data.get("error")
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("type") or "")
            message = str(err.get("message") or "")
            return code, message[:300]
        return "", str(data.get("message") or data)[:300]

    @classmethod
    def _response_error(cls, resp: httpx.Response) -> LLMProviderError:
        provider_code, message = cls._error_fields(resp)
        raw = f"{provider_code} {message}".lower()
        status = resp.status_code

        if (
            status == 402
            or "insufficient_quota" in raw
            or "quota_exceeded" in raw
            or "billing" in raw
            or "余额" in raw
            or "额度" in raw
        ):
            return LLMProviderError(
                f"额度不足 {status}: {message}",
                status_code=status,
                provider_code=provider_code,
                code="quota_exhausted",
                user_message="该 API Key 额度不足，请充值或切换模型",
                detail=message,
            )
        if status == 401 or "invalid_api_key" in raw or "unauthorized" in raw:
            return LLMProviderError(
                f"鉴权失败 {status}: {message}",
                status_code=status,
                provider_code=provider_code,
                code="auth_failed",
                user_message="API Key 无效或已失效，请在服务端更新",
                detail=message,
            )
        if status == 403 or "permission" in raw or "forbidden" in raw:
            return LLMProviderError(
                f"无权限 {status}: {message}",
                status_code=status,
                provider_code=provider_code,
                code="permission_denied",
                user_message="该 Key 无权访问此模型",
                detail=message,
            )
        if "context_length" in raw or "maximum context" in raw or "too many tokens" in raw:
            return LLMBadRequest(
                f"上下文超限 {status}: {message}",
                status_code=status,
                provider_code=provider_code,
                code="context_length_exceeded",
                user_message="上下文超出模型限制，请缩短输入或换长上下文模型",
            )
        return LLMBadRequest(
            f"请求被拒绝 {status}: {message}",
            status_code=status,
            provider_code=provider_code,
            code="bad_request",
        )

    @staticmethod
    def _backoff(attempt: int, error: Exception | None) -> float:
        """指数退避 + 抖动；限流时优先听服务端的 retry-after。"""
        if isinstance(error, LLMRateLimited) and error.retry_after_s:
            return min(error.retry_after_s, 30.0)
        base = 0.5 * (2 ** (attempt - 1))
        return min(base + random.uniform(0, 0.3), 30.0)
