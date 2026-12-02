# -*- coding: utf-8 -*-
"""P1-1 Redis 健康只读工具。

购物车/下单慢时，光看 ms_dependency_up=1 不够：Redis 容器 up 但 CLIENT PAUSE、
阻塞客户端、命令变慢都会让上层超时。本工具用 docker exec 跑只读 redis-cli，
采 PING 往返延迟 + INFO clients/stats，给出「Redis 处理延迟 / 阻塞 / 拒绝连接」判定，
帮助区分应用慢与共享依赖层慢。只读，不做任何写操作。
"""
from __future__ import annotations

import re
import time
from typing import Any

from tools.base import BaseTool, ToolResult
from tools.docker_tools import _run_cmd

_CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")


def parse_redis_info(text: str) -> dict[str, str]:
    """解析 redis-cli INFO 输出为 key→value（跳过注释与_section_标题）。"""
    info: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        info[key.strip()] = value.strip()
    return info


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    idx = min(len(sorted_vals) - 1, int(round(pct * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


def assess_redis(ping_ms: list[float], info: dict[str, Any], *, baseline_ms: float = 50.0) -> dict[str, Any]:
    """根据 PING 采样与 INFO 指标给出健康判定与标记。"""
    def _num(key: str, default: float = 0.0) -> float:
        try:
            return float(info.get(key, default))
        except (TypeError, ValueError):
            return default

    pings = sorted(float(x) for x in ping_ms)
    p50 = _percentile(pings, 0.50)
    p95 = _percentile(pings, 0.95)
    blocked = int(_num("blocked_clients"))
    connected = int(_num("connected_clients"))
    rejected = int(_num("rejected_connections"))

    flags: list[str] = []
    if p95 is not None and baseline_ms > 0 and p95 > baseline_ms * 5:
        flags.append("redis_latency_high")
    if blocked > 0:
        flags.append("redis_blocked_clients")
    if rejected > 0:
        flags.append("redis_rejected_connections")

    return {
        "ping_samples": len(pings),
        "ping_p50_ms": round(p50, 2) if p50 is not None else None,
        "ping_p95_ms": round(p95, 2) if p95 is not None else None,
        "baseline_ms": baseline_ms,
        "blocked_clients": blocked,
        "connected_clients": connected,
        "rejected_connections": rejected,
        "keyspace_hits": _num("keyspace_hits"),
        "keyspace_misses": _num("keyspace_misses"),
        "instantaneous_ops_per_sec": _num("instantaneous_ops_per_sec"),
        "flags": flags,
        "healthy": not flags,
    }


class RedisHealthTool(BaseTool):
    name = "redis_health"
    description = (
        "查 Redis 健康：PING 往返延迟(P50/P95)、blocked_clients、connected_clients、"
        "rejected_connections、keyspace hits/misses、瞬时 OPS。用于区分应用慢与 Redis 层慢/阻塞"
        "（容器 up 不代表 Redis 处理正常）。只读。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "container": {"type": "string", "description": "Redis 容器名，默认 ms-redis", "default": "ms-redis"},
            "samples": {"type": "integer", "description": "PING 采样次数，默认 5", "default": 5, "minimum": 1, "maximum": 10},
            "baseline_ms": {"type": "number", "description": "PING 基线毫秒(含 docker exec 开销)，P95 超 5 倍判延迟", "default": 50.0},
        },
        "required": [],
    }

    async def _run(self, container: str = "ms-redis", samples: int = 5, baseline_ms: float = 50.0) -> ToolResult:
        if not _CONTAINER_RE.fullmatch(container):
            return ToolResult(ok=False, error=f"非法容器名：{container}")
        code, out, err = await _run_cmd(["docker", "exec", container, "redis-cli", "INFO"])
        if code != 0:
            return ToolResult(ok=False, error=f"redis-cli INFO 失败: {(err or out).strip()[:300]}")
        info = parse_redis_info(out)

        pings: list[float] = []
        for _ in range(max(1, min(int(samples), 10))):
            started = time.perf_counter()
            c, o, _e = await _run_cmd(["docker", "exec", container, "redis-cli", "PING"], timeout_s=10)
            elapsed = (time.perf_counter() - started) * 1000
            if c == 0 and "PONG" in o:
                pings.append(elapsed)

        assessment = assess_redis(pings, info, baseline_ms=float(baseline_ms))
        return ToolResult(ok=True, data={"container": container, **assessment})