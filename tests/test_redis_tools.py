# -*- coding: utf-8 -*-
"""P1-1 Redis 健康只读工具：解析 INFO + PING 采样判定，区分应用慢与 Redis 层慢/阻塞。"""
from __future__ import annotations

from tools.redis_tools import assess_redis, parse_redis_info


def test_parse_redis_info_skips_comments_and_sections():
    text = (
        "# Clients\nconnected_clients:12\nblocked_clients:2\n"
        "# Stats\nrejected_connections:3\nkeyspace_hits:100\nkeyspace_misses:5\n"
    )
    info = parse_redis_info(text)
    assert info["connected_clients"] == "12"
    assert info["blocked_clients"] == "2"
    assert info["rejected_connections"] == "3"
    assert "# Clients" not in info


def test_assess_redis_flags_blocked_and_high_latency():
    info = {"blocked_clients": "2", "connected_clients": "10", "rejected_connections": "0"}
    r = assess_redis([0.5, 0.6, 0.7, 8.0, 9.0], info, baseline_ms=1.0)
    assert "redis_blocked_clients" in r["flags"]
    assert "redis_latency_high" in r["flags"]      # p95≈9 > 基线5倍
    assert r["healthy"] is False
    assert r["blocked_clients"] == 2


def test_assess_redis_healthy_when_fast_and_unblocked():
    info = {"blocked_clients": "0", "connected_clients": "5", "rejected_connections": "0"}
    r = assess_redis([0.3, 0.4, 0.5], info, baseline_ms=1.0)
    assert r["flags"] == []
    assert r["healthy"] is True


def test_assess_redis_flags_rejected_connections():
    info = {"blocked_clients": "0", "rejected_connections": "7"}
    r = assess_redis([0.4], info, baseline_ms=1.0)
    assert "redis_rejected_connections" in r["flags"]