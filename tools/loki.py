# -*- coding: utf-8 -*-
"""Loki 日志工具（W4 日志面）。

为什么日志要单独做一层，而不是让模型直接调 Loki HTTP：
1. Loki 的返回是纳秒时间戳 + 嵌套 streams，直接丢给模型既贵又难读；
2. 日志必须**限流**：一次事故可能几万行，工具侧截断比靠提示词约束可靠；
3. 只读边界要写在工具里——这里只有 query_range，没有任何删除/写入接口。
"""

from __future__ import annotations

import re
import time
from typing import Any

import httpx

from app.config import get_settings
from tools.base import BaseTool, ToolResult

# 单条日志截断长度：Java 栈/JSON 一行几千字符，全文返回会把上下文撑爆
LINE_MAX_CHARS = 400
# 全部返回内容的总字符上限（约 2k token 量级）
TOTAL_MAX_CHARS = 6000


class LokiClient:
    def __init__(self, base_url: str | None = None, timeout_s: float | None = None) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.loki_url).rstrip("/")
        self.timeout_s = timeout_s or settings.scrape_timeout_s

    async def query_range(
        self, query: str, minutes: int = 15, limit: int = 100, direction: str = "backward"
    ) -> dict[str, Any]:
        end_ns = int(time.time() * 1e9)
        start_ns = end_ns - int(minutes * 60 * 1e9)
        params = {
            "query": query,
            "start": str(start_ns),
            "end": str(end_ns),
            "limit": str(limit),
            "direction": direction,
        }
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            resp = await client.get(f"{self.base_url}/loki/api/v1/query_range", params=params)
            resp.raise_for_status()
            payload = resp.json()
        if payload.get("status") != "success":
            raise RuntimeError(f"Loki 返回失败: {str(payload)[:200]}")
        return payload


def _ns_to_iso(ts_ns: str) -> str:
    """Loki 的纳秒时间戳转本地可读时间；解析失败时原样返回。"""
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(int(ts_ns) / 1e9))
    except (TypeError, ValueError):
        return str(ts_ns)


class QueryLogsTool(BaseTool):
    name = "query_logs"
    description = (
        "用 LogQL 查询 Loki 中的容器日志，用于确认服务是否真的在报错、错误从什么时候开始。"
        "查询串必须带流选择器，例如 {service=\"svc-orders\"} 或 {container=~\".+\"}；"
        "返回已按时间倒序压缩的日志行（单行与原总量都有截断），适合快速定位异常起点。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "LogQL 查询，例如 {service=\"svc-carts\"} |= \"error\"",
            },
            "minutes": {
                "type": "integer",
                "description": "回溯多少分钟，默认 15",
                "default": 15,
                "minimum": 1,
                "maximum": 1440,
            },
            "limit": {
                "type": "integer",
                "description": "最多取多少行（取回后再本地截断），默认 100",
                "default": 100,
                "minimum": 1,
                "maximum": 500,
            },
            "keyword": {
                "type": "string",
                "description": "可选：只保留包含该关键字的行（不区分大小写的正则）",
            },
        },
        "required": ["query"],
    }

    def __init__(self, client: LokiClient | None = None) -> None:
        self.client = client or LokiClient()

    async def _run(
        self, query: str, minutes: int = 15, limit: int = 100, keyword: str | None = None
    ) -> ToolResult:
        payload = await self.client.query_range(query, minutes=minutes, limit=limit)
        streams = ((payload.get("data") or {}).get("result") or [])

        pattern = re.compile(keyword, re.IGNORECASE) if keyword else None
        rows: list[dict[str, Any]] = []
        matched = 0
        truncated = False
        budget = TOTAL_MAX_CHARS

        for stream in streams:
            labels = stream.get("stream") or {}
            keep = {k: v for k, v in labels.items() if k in ("container", "service", "stream", "project")}
            for ts, line in stream.get("values") or []:
                matched += 1
                if pattern and not pattern.search(line):
                    continue
                if budget <= 0:
                    truncated = True
                    break
                text = line if len(line) <= LINE_MAX_CHARS else line[:LINE_MAX_CHARS] + "…(截断)"
                budget -= len(text)
                rows.append({"time": _ns_to_iso(ts), "labels": keep, "line": text})
            if budget <= 0:
                truncated = True
                break

        rows.sort(key=lambda r: r["time"], reverse=True)
        return ToolResult(
            ok=True,
            data={
                "query": query,
                "window_minutes": minutes,
                "streams": len(streams),
                "matched_lines": matched,
                "returned": len(rows),
                "logs": rows,
            },
            truncated=truncated,
            meta={"raw_bytes": len(str(payload))},
        )
