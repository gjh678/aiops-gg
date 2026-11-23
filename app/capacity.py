# -*- coding: utf-8 -*-
"""P1 · 磁盘空间趋势预测。

只复用现有 Prometheus/node_exporter 指标，不新增采集器或 Agent 服务。
输出用于巡检日报的容量风险，不执行任何清理动作。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import urlopen

from app.config import get_settings

# 过滤掉内存盘、容器层和明显的运行时挂载
FILESYSTEM_FILTER = (
    '{job="node",fstype!~"tmpfs|devtmpfs|overlay|squashfs|ramfs",'
    'mountpoint!~"/run.*|/var/lib/docker.*|/snap/.*"}'
)
HORIZON_DAYS = 7
LOOKBACK = "6h"


class CapacityError(RuntimeError):
    """Prometheus 查询失败或返回不可用数据。"""


@dataclass
class DiskForecast:
    instance: str
    device: str
    mountpoint: str
    fstype: str
    avail_bytes: float
    size_bytes: float
    used_percent: float
    growth_bytes_per_day: float | None
    days_to_full: float | None
    severity: str
    prediction_available: bool


def _query(prometheus_url: str, query: str, timeout_s: float) -> list[dict[str, Any]]:
    url = prometheus_url.rstrip("/") + "/api/v1/query?" + urlencode({"query": query})
    try:
        with urlopen(url, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise CapacityError(f"Prometheus 查询失败: {type(exc).__name__}: {exc}") from exc
    result = (payload.get("data") or {}).get("result")
    if not isinstance(result, list):
        raise CapacityError("Prometheus 返回格式异常")
    return result


def _number(item: dict[str, Any]) -> float | None:
    value = item.get("value")
    if not isinstance(value, list) or len(value) < 2:
        return None
    try:
        return float(value[1])
    except (TypeError, ValueError):
        return None


def _key(metric: dict[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(metric.get("instance") or ""),
        str(metric.get("device") or ""),
        str(metric.get("mountpoint") or ""),
        str(metric.get("fstype") or ""),
    )


def _severity(days_to_full: float | None, prediction_available: bool) -> str:
    if not prediction_available or days_to_full is None:
        return "unknown"
    if days_to_full <= 7:
        return "critical"
    if days_to_full <= 30:
        return "warning"
    return "ok"


def build_forecasts(
    avail_items: list[dict[str, Any]],
    size_items: list[dict[str, Any]],
    predicted_items: list[dict[str, Any]],
    *,
    horizon_days: int = HORIZON_DAYS,
) -> list[dict[str, Any]]:
    """把 Prometheus 向量转换成可展示的容量预测。纯函数，便于测试。"""
    sizes = {_key(item.get("metric") or {}): _number(item) for item in size_items}
    predicted = {_key(item.get("metric") or {}): _number(item) for item in predicted_items}
    out: list[dict[str, Any]] = []
    for item in avail_items:
        metric = item.get("metric") or {}
        key = _key(metric)
        avail = _number(item)
        size = sizes.get(key)
        if avail is None or size is None or size <= 0:
            continue
        prediction = predicted.get(key)
        prediction_available = prediction is not None
        growth: float | None = None
        days: float | None = None
        if prediction is not None:
            growth = (avail - prediction) / max(1, horizon_days)
            if growth > 0:
                days = avail / growth
        used = max(0.0, min(100.0, (size - avail) / size * 100.0))
        out.append(
            {
                "instance": key[0],
                "device": key[1],
                "mountpoint": key[2],
                "fstype": key[3],
                "avail_bytes": round(avail, 2),
                "size_bytes": round(size, 2),
                "used_percent": round(used, 2),
                "growth_bytes_per_day": round(growth, 2) if growth is not None else None,
                "days_to_full": round(days, 2) if days is not None else None,
                "severity": _severity(days, prediction_available),
                "prediction_available": prediction_available,
            }
        )
    out.sort(key=lambda x: ({"critical": 0, "warning": 1, "unknown": 2, "ok": 3}.get(x["severity"], 9), x.get("days_to_full") or math.inf))
    return out


def forecast_disks(
    *,
    prometheus_url: str | None = None,
    timeout_s: float | None = None,
    horizon_days: int = HORIZON_DAYS,
) -> dict[str, Any]:
    settings = get_settings()
    base = prometheus_url or settings.prometheus_url
    timeout = timeout_s or settings.scrape_timeout_s
    avail = _query(base, f"node_filesystem_avail_bytes{FILESYSTEM_FILTER}", timeout)
    size = _query(base, f"node_filesystem_size_bytes{FILESYSTEM_FILTER}", timeout)
    predicted = _query(
        base,
        f"predict_linear(node_filesystem_avail_bytes{FILESYSTEM_FILTER}[{LOOKBACK}], {horizon_days * 86400})",
        timeout,
    )
    items = build_forecasts(avail, size, predicted, horizon_days=horizon_days)
    warnings = [x for x in items if x["severity"] in {"critical", "warning"}]
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "horizon_days": horizon_days,
        "lookback": LOOKBACK,
        "items": items,
        "warning_count": len(warnings),
        "data_status": "ok" if items else "missing",
    }
