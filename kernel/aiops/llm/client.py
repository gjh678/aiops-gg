# -*- coding: utf-8 -*-
"""OpenAI 兼容协议的异步客户端。

自带重试与超时。**这不是「黑盒执行器」**——它只负责一次 HTTP 往返，
循环怎么转、工具什么时候调，全在内核里，本文件不参与决策。
"""
from __future__ import annotations

import asyncio
import json
import time

import httpx

from .base import LLMResponse, ToolCall, Usage


class LLMError(RuntimeError):
    """LLM 调用失败（已重试仍失败）。"""


class LLMClient:
    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key: str,
        temperature: float = 0.2,
        timeout_s: float = 60.0,
        max_retries: int = 3,
    ) -> None:
        if not api_key:
            raise LLMError("未提供 API Key（环境变量 DEEPSEEK_API_KEY）")
        self.model = model
        self.temperature = temperature
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout_s,
        )
        self._max_retries = max_retries

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "LLMClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def chat(self, messages: list[dict], tools: list[dict] | None = None) -> LLMResponse:
        """一次往返。可重试的失败（429 / 5xx / 网络）指数退避重试。"""
        payload: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        last_err: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                resp = await self._client.post("/chat/completions", json=payload)
                if resp.status_code in (429, 500, 502, 503, 504):
                    raise httpx.HTTPStatusError(
                        f"retryable {resp.status_code}", request=resp.request, response=resp
                    )
                resp.raise_for_status()
                return self._parse(resp.json())
            except httpx.HTTPStatusError as e:
                last_err = e
                if e.response.status_code not in (429, 500, 502, 503, 504):
                    raise LLMError(
                        f"LLM {e.response.status_code}: {e.response.text[:300]}"
                    ) from e
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last_err = e

            if attempt < self._max_retries - 1:
                await asyncio.sleep(2 ** attempt)   # 1s, 2s, 4s

        raise LLMError(f"LLM 调用重试 {self._max_retries} 次仍失败: {last_err}")

    @staticmethod
    def _parse(data: dict) -> LLMResponse:
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}

        calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw_args = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw_args)
            except json.JSONDecodeError:
                # 模型偶尔给非法 JSON：不崩，交给工具层报参数错误
                args = {"__raw__": raw_args, "__parse_error__": True}
            calls.append(ToolCall(id=tc.get("id", ""), name=fn.get("name", ""), arguments=args))

        u = data.get("usage") or {}
        return LLMResponse(
            content=msg.get("content"),
            tool_calls=calls,
            usage=Usage(
                prompt_tokens=u.get("prompt_tokens", 0),
                completion_tokens=u.get("completion_tokens", 0),
            ),
        )


class TimedCall:
    """给调用打墙钟耗时，供 trace 记录。"""

    def __init__(self) -> None:
        self.t0 = time.perf_counter()

    @property
    def ms(self) -> int:
        return int((time.perf_counter() - self.t0) * 1000)
