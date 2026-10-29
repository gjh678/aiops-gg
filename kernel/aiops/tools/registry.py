# -*- coding: utf-8 -*-
"""工具层：注册表 + 三级风险闸门。

**这里有本设计的核心安全主张。**

工具是「按名字调用的固定函数」，不是「任意 shell」——agent 在结构上就调不出
注册表以外的能力。而风险分级让「写操作」和「破坏性动作」在**调用点**就被拒绝：

    READONLY   只读诊断 → 自动执行
    APPROVAL   写操作   → 内核直接拒绝，返回「需人工审批」给模型，永不执行
    FORBIDDEN  破坏性   → 内核直接拒绝，且不提供「审批后可执行」的通道

这比「拦命令行文本」强一个量级：命令行黑名单永远列不完（实测 7 轮仍能找出绕过），
而封闭工具面是**构造性**的——没注册的函数，模型连请求都发不出来。
"""
from __future__ import annotations

import asyncio
import inspect
import json
from dataclasses import dataclass, field, replace
from enum import Enum
from typing import Any, Callable

from pydantic import BaseModel, ValidationError


class ToolExecutionError(RuntimeError):
    """工具执行失败；默认视为不可重试。"""


class RetryableToolError(ToolExecutionError):
    """可安全重试的瞬时故障（网络、超时、远端返回失败等）。"""


class Risk(str, Enum):
    READONLY = "readonly"
    APPROVAL = "approval"
    FORBIDDEN = "forbidden"


@dataclass
class ToolResult:
    """一次工具调用的结果。

    content  —— 给模型看的（可能已截断/摘要）
    raw      —— 完整原始输出，**只落盘、不进上下文**
    """

    name: str
    ok: bool
    content: str
    raw: str = ""
    blocked: bool = False
    error: str | None = None
    risk: Risk = Risk.READONLY
    duration_ms: int = 0
    attempts: int = 1
    deduplicated: bool = False

    def to_message(self) -> str:
        """渲染成回填给模型的一段文本。"""
        if self.blocked:
            return f"[被护栏拒绝] {self.content}"
        if self.error:
            return f"[工具错误] {self.error}"
        return self.content


@dataclass
class Tool:
    name: str
    description: str
    params: type[BaseModel] | dict
    fn: Callable[..., Any]
    risk: Risk = Risk.READONLY
    tags: list[str] = field(default_factory=list)
    idempotent: bool = True
    timeout_s: float | None = None

    def json_schema(self) -> dict:
        if isinstance(self.params, type) and issubclass(self.params, BaseModel):
            js = self.params.model_json_schema()
            return {
                "type": "object",
                "properties": js.get("properties", {}),
                "required": js.get("required", []),
            }
        return self.params

    def openai_schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.json_schema(),
            },
        }


class ToolRegistry:
    """工具注册、风险闸门、参数校验、超时、重试与并发幂等去重。"""

    def __init__(
        self,
        tools: list[Tool] | None = None,
        *,
        max_retries: int = 2,
        retry_backoff_s: float = 0.25,
        default_timeout_s: float | None = 35.0,
    ) -> None:
        self._tools: dict[str, Tool] = {}
        self._inflight: dict[str, asyncio.Task[ToolResult]] = {}
        self._max_retries = max(0, int(max_retries))
        self._retry_backoff_s = max(0.0, float(retry_backoff_s))
        self._default_timeout_s = default_timeout_s
        for t in tools or []:
            self.register(t)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"工具重名: {tool.name}")
        self._tools[tool.name] = tool

    def __contains__(self, name: str) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def schemas(self) -> list[dict]:
        return [t.openai_schema() for t in self._tools.values()]

    async def call(self, name: str, arguments: dict) -> ToolResult:
        """执行一次工具调用。

        风险闸门在工具函数之前拦截；参数经 Pydantic 校验后才执行。只读且
        幂等的工具会做有限重试，并对同时发生的完全相同调用共享一次执行。
        """
        tool = self._tools.get(name)
        if tool is None:
            return ToolResult(
                name=name,
                ok=False,
                content=f"未知工具 {name}；可用工具：{', '.join(self._tools)}",
                error="unknown_tool",
            )

        # ---- 护栏：结构性拒绝，不经用户、不经模型 ----
        if tool.risk is Risk.FORBIDDEN:
            return ToolResult(
                name=name,
                ok=False,
                blocked=True,
                risk=tool.risk,
                content=(
                    f"{name} 属破坏性动作，本系统默认禁止执行。"
                    "请改为在处置建议中列出该动作，交由核心自然人手工执行。"
                ),
            )
        if tool.risk is Risk.APPROVAL:
            return ToolResult(
                name=name,
                ok=False,
                blocked=True,
                risk=tool.risk,
                content=(
                    f"{name} 属写操作，需人工审批后方可执行。"
                    "本岗只能输出处置建议，不得声称已执行。"
                ),
            )

        # ---- 参数校验（Pydantic）----
        kwargs = arguments
        if isinstance(tool.params, type) and issubclass(tool.params, BaseModel):
            if arguments.get("__parse_error__"):
                return ToolResult(
                    name=name,
                    ok=False,
                    content="参数不是合法 JSON，请重新给出工具调用。",
                    error="bad_json_arguments",
                )
            try:
                kwargs = tool.params(**arguments).model_dump()
            except ValidationError as e:
                return ToolResult(
                    name=name,
                    ok=False,
                    content=f"参数校验失败：{e.errors()}",
                    error="invalid_arguments",
                )

        # 只读且显式幂等的工具才允许自动重试；写操作永远不进入执行面。
        can_dedupe = tool.risk is Risk.READONLY and tool.idempotent
        key = ""
        if can_dedupe:
            key = json.dumps(
                {"tool": name, "args": kwargs},
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=str,
            )
            pending = self._inflight.get(key)
            if pending is not None:
                result = await asyncio.shield(pending)
                return replace(result, deduplicated=True)

        task = asyncio.create_task(self._execute_with_retry(tool, kwargs))
        if can_dedupe:
            self._inflight[key] = task
        try:
            return await task
        finally:
            if can_dedupe and self._inflight.get(key) is task:
                self._inflight.pop(key, None)

    async def _execute_with_retry(self, tool: Tool, kwargs: dict) -> ToolResult:
        t0 = asyncio.get_running_loop().time()
        max_attempts = self._max_retries + 1 if tool.idempotent else 1
        timeout_s = tool.timeout_s if tool.timeout_s is not None else self._default_timeout_s

        for attempt in range(1, max_attempts + 1):
            try:
                raw = await self._invoke_once(tool, kwargs, timeout_s)
                break
            except RetryableToolError as e:
                if attempt >= max_attempts:
                    return ToolResult(
                        name=tool.name,
                        ok=False,
                        content="",
                        error=f"{type(e).__name__}: {e}",
                        risk=tool.risk,
                        duration_ms=int((asyncio.get_running_loop().time() - t0) * 1000),
                        attempts=attempt,
                    )
                delay = min(self._retry_backoff_s * (2 ** (attempt - 1)), 2.0)
                if delay:
                    await asyncio.sleep(delay)
            except ToolExecutionError as e:
                return ToolResult(
                    name=tool.name,
                    ok=False,
                    content="",
                    error=f"{type(e).__name__}: {e}",
                    risk=tool.risk,
                    duration_ms=int((asyncio.get_running_loop().time() - t0) * 1000),
                    attempts=attempt,
                )
            except Exception as e:  # noqa: BLE001 - 工具错误不应打崩整个任务
                return ToolResult(
                    name=tool.name,
                    ok=False,
                    content="",
                    error=f"{type(e).__name__}: {e}",
                    risk=tool.risk,
                    duration_ms=int((asyncio.get_running_loop().time() - t0) * 1000),
                    attempts=attempt,
                )

        raw_text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
        return ToolResult(
            name=tool.name,
            ok=True,
            content=raw_text,
            raw=raw_text,
            risk=tool.risk,
            duration_ms=int((asyncio.get_running_loop().time() - t0) * 1000),
            attempts=attempt,
        )

    async def _invoke_once(self, tool: Tool, kwargs: dict, timeout_s: float | None) -> Any:
        try:
            if inspect.iscoroutinefunction(tool.fn):
                coro = tool.fn(**kwargs)
            else:
                coro = asyncio.to_thread(tool.fn, **kwargs)
            if timeout_s is None:
                return await coro
            return await asyncio.wait_for(coro, timeout=timeout_s)
        except TimeoutError as e:
            raise RetryableToolError(f"执行超过 {timeout_s:g}s") from e
