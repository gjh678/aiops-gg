# -*- coding: utf-8 -*-
"""P1 · 服务 SLO / 异常检测。

只做只读 HTTP 探测，不执行修复。结果用于巡检日报或工作台的服务健康视图。

设计边界：
- 不依赖 Prometheus 历史数据也能工作；
- 连续多次探测，区分 healthy / degraded / anomaly / missing；
- 连接失败是“已观测异常”，配置缺失才是 missing；
- 不把一次抖动直接判成故障，也不把全失败包装成“未知”。
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_ATTEMPTS = 3
DEFAULT_MAX_LATENCY_MS = 800
MAX_ATTEMPTS = 10
MAX_TARGETS = 20
MAX_URL_LENGTH = 500


@dataclass(frozen=True)
class SLOTarget:
    service_id: str
    url: str
    expected_status: int = 200
    max_latency_ms: int = DEFAULT_MAX_LATENCY_MS
    attempts: int = DEFAULT_ATTEMPTS


@dataclass
class ProbeSample:
    ok: bool
    status_code: int | None
    latency_ms: int
    error: str = ""


def _once(url: str, expected_status: int, timeout_s: float) -> ProbeSample:
    started = time.perf_counter()
    try:
        req = Request(url, headers={"User-Agent": "aiops-p1-slo/1.0"})
        with urlopen(req, timeout=timeout_s) as resp:
            code = int(getattr(resp, "status", 0))
        latency = int((time.perf_counter() - started) * 1000)
        return ProbeSample(code == expected_status, code, latency, "" if code == expected_status else f"HTTP {code}")
    except HTTPError as exc:
        latency = int((time.perf_counter() - started) * 1000)
        return ProbeSample(False, int(exc.code), latency, f"HTTP {exc.code}")
    except (URLError, TimeoutError, OSError) as exc:
        latency = int((time.perf_counter() - started) * 1000)
        return ProbeSample(False, None, latency, f"{type(exc).__name__}: {exc}")


def validate_target(target: SLOTarget) -> str:
    """返回空串表示合法，否则返回可展示的错误。"""
    if not target.service_id.strip():
        return "service_id 不能为空"
    if not target.url.startswith(("http://", "https://")):
        return "url 必须是 http:// 或 https://"
    if len(target.url) > MAX_URL_LENGTH:
        return "url 过长"
    if not 100 <= target.expected_status <= 599:
        return "expected_status 非法"
    if not 1 <= target.attempts <= MAX_ATTEMPTS:
        return "attempts 必须在 1-10"
    if not 1 <= target.max_latency_ms <= 60000:
        return "max_latency_ms 非法"
    return ""


def evaluate_target(
    target: SLOTarget,
    *,
    timeout_s: float = 2.0,
    probe: Callable[[str, int, float], ProbeSample] | None = None,
) -> dict[str, Any]:
    """执行一次 SLO 采样；probe 可注入，测试不访问网络。"""
    invalid = validate_target(target)
    if invalid:
        return {
            "service_id": target.service_id,
            "url": target.url,
            "status": "missing",
            "slo_pass": False,
            "availability": None,
            "error_rate": None,
            "avg_latency_ms": None,
            "max_latency_ms": None,
            "attempts": 0,
            "samples": [],
            "detail": invalid,
        }

    fn = probe or _once
    attempts = target.attempts
    samples = [fn(target.url, target.expected_status, timeout_s) for _ in range(attempts)]
    ok_count = sum(1 for s in samples if s.ok)
    availability = ok_count / attempts if attempts else 0.0
    error_rate = 1.0 - availability
    latencies = [s.latency_ms for s in samples]
    success_latencies = [s.latency_ms for s in samples if s.ok]
    avg_latency = int(sum(latencies) / len(latencies)) if latencies else None
    success_avg = int(sum(success_latencies) / len(success_latencies)) if success_latencies else None

    if ok_count == 0:
        status = "anomaly"
    elif error_rate > 0 or (avg_latency or 0) > target.max_latency_ms:
        status = "degraded"
    else:
        status = "healthy"
    slo_pass = availability >= 1.0 and (success_avg or 0) <= target.max_latency_ms
    evidence = "slo-" + hashlib.sha256(
        f"{target.service_id}|{target.url}|{availability}|{avg_latency}|{ok_count}".encode("utf-8")
    ).hexdigest()[:16]
    detail = (
        f"可用性 {ok_count}/{attempts}，平均延迟 {avg_latency if avg_latency is not None else '未知'}ms，"
        f"期望延迟 ≤{target.max_latency_ms}ms"
    )
    if status == "anomaly":
        detail += f"；首次错误：{samples[0].error or 'HTTP 状态不符'}"
    return {
        "service_id": target.service_id,
        "url": target.url,
        "status": status,
        "slo_pass": slo_pass,
        "availability": round(availability, 4),
        "error_rate": round(error_rate, 4),
        "avg_latency_ms": avg_latency,
        "max_latency_ms": max(latencies) if latencies else None,
        "attempts": attempts,
        "samples": [s.__dict__ for s in samples],
        "evidence_id": evidence,
        "detail": detail,
    }


def evaluate_targets(
    targets: list[SLOTarget],
    *,
    timeout_s: float = 2.0,
    probe: Callable[[str, int, float], ProbeSample] | None = None,
) -> dict[str, Any]:
    """批量评估；超过上限的目标直接拒绝，避免一次请求打爆探测端。"""
    if len(targets) > MAX_TARGETS:
        raise ValueError(f"单次最多检查 {MAX_TARGETS} 个目标")
    items = [evaluate_target(t, timeout_s=timeout_s, probe=probe) for t in targets]
    counts = {k: sum(1 for i in items if i["status"] == k) for k in ("healthy", "degraded", "anomaly", "missing")}
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "count": len(items),
        "items": items,
        "summary": counts,
        "slo_pass": bool(items) and all(i["slo_pass"] for i in items),
    }
