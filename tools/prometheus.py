"""Prometheus 工具：查指标、查目标、查告警。

设计要点（也是面试可讲的部分）：
- 不返回原始 Prometheus JSON，而是先做**摘要压缩**：只留 metric 标签 + 值/序列点；
- 默认截断到 10 条序列，避免一次查询把上下文撑爆；
- 原始响应可通过 meta 里的 raw_bytes 看到体量，用来证明"压缩比"。
"""

from __future__ import annotations

from typing import Any

import httpx

from app.config import get_settings
from tools.base import BaseTool, ToolResult


class PrometheusClient:
    def __init__(self, base_url: str | None = None, timeout_s: float | None = None) -> None:
        settings = get_settings()
        self.base_url = (base_url or settings.prometheus_url).rstrip("/")
        self.timeout_s = timeout_s or settings.scrape_timeout_s

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            resp = await client.get(f"{self.base_url}{path}", params=params)
            resp.raise_for_status()
            payload = resp.json()
        if payload.get("status") != "success":
            raise RuntimeError(f"Prometheus 返回失败: {str(payload)[:200]}")
        return payload

    async def query(self, promql: str) -> dict[str, Any]:
        return await self._get("/api/v1/query", {"query": promql})

    async def query_range(self, promql: str, start: float, end: float, step: str = "60s") -> dict[str, Any]:
        return await self._get(
            "/api/v1/query_range",
            {"query": promql, "start": start, "end": end, "step": step},
        )

    async def targets(self) -> dict[str, Any]:
        return await self._get("/api/v1/targets")

    async def alerts(self) -> dict[str, Any]:
        return await self._get("/api/v1/alerts")

    async def rules(self) -> dict[str, Any]:
        return await self._get("/api/v1/rules")


def _slim_value(value: Any, max_points: int = 20) -> Any:
    """instant 是 [ts, "v"]；range 是 [[ts, "v"], ...]。统一裁剪。"""
    if isinstance(value, list) and value and isinstance(value[0], list):
        return value[-max_points:]
    return value


class QueryMetricsTool(BaseTool):
    name = "query_metrics"
    description = (
        "用 PromQL 查询 Prometheus 指标。适合判断 CPU/内存/磁盘/网络是否异常，"
        "或验证某个指标在时间窗口内的变化趋势。示例："
        "100-(avg(rate(node_cpu_seconds_total{mode=\"idle\"}[2m]))*100)"
    )
    parameters = {
        "type": "object",
        "properties": {
            "promql": {"type": "string", "description": "PromQL 表达式"},
            "max_series": {
                "type": "integer",
                "description": "最多返回多少条序列，默认 10",
                "default": 10,
                "minimum": 1,
                "maximum": 50,
            },
            "max_points": {
                "type": "integer",
                "description": "每条序列最多保留多少个数据点，默认 10",
                "default": 10,
            },
        },
        "required": ["promql"],
    }

    def __init__(self, client: PrometheusClient | None = None) -> None:
        self.client = client or PrometheusClient()

    async def _run(self, promql: str, max_series: int = 10, max_points: int = 10) -> ToolResult:
        payload = await self.client.query(promql)
        data = payload.get("data", {})
        result = data.get("result", [])
        truncated = len(result) > max_series

        series = []
        for item in result[:max_series]:
            series.append(
                {
                    "metric": {
                        k: v
                        for k, v in (item.get("metric") or {}).items()
                        # asset_id/service 是作用域过滤的依据，必须保留；
                        # ifDescr/probe 用于网络设备与黑盒探测的可读性
                        if k in ("__name__", "instance", "job", "mode", "device", "mountpoint",
                                 "service", "asset_id", "kind", "ifDescr", "probe")
                    },
                    "value": _slim_value(item.get("value") or item.get("values"), max_points),
                }
            )

        return ToolResult(
            ok=True,
            data={
                # 把原始表达式一起返回：模型必须对照表达式解读数值，否则极易把
                # "100-(idle*100)" 算出的 1.46 误读成 "idle 只有 1.46%"
                "query": promql,
                "result_type": data.get("resultType"),
                "series_count": len(result),
                "returned": len(series),
                "series": series,
            },
            truncated=truncated,
            meta={"raw_bytes": len(str(payload))},
        )


class GetTargetsTool(BaseTool):
    name = "get_targets"
    description = "查看 Prometheus 当前抓取的目标及其健康状态，用于判断'是采集断了'还是'服务真的挂了'。"
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, client: PrometheusClient | None = None) -> None:
        self.client = client or PrometheusClient()

    async def _run(self) -> ToolResult:
        payload = await self.client.targets()
        active = (payload.get("data") or {}).get("activeTargets", [])
        rows = [
            {
                "job": t.get("labels", {}).get("job"),
                "instance": t.get("labels", {}).get("instance"),
                # 资产/服务标签必须透出：否则无法判断跨资产归属，也无法做作用域过滤
                "asset_id": t.get("labels", {}).get("asset_id"),
                "service": t.get("labels", {}).get("service"),
                "kind": t.get("labels", {}).get("kind"),
                "health": t.get("health"),
                "last_error": (t.get("lastError") or "")[:120],
                "last_scrape": t.get("lastScrape"),
            }
            for t in active
        ]
        down = [r for r in rows if r["health"] != "up"]
        return ToolResult(
            ok=True,
            data={"total": len(rows), "down": len(down), "targets": rows},
            meta={"raw_bytes": len(str(payload))},
        )


class GetAlertsTool(BaseTool):
    name = "get_alerts"
    description = "查看 Prometheus 当前处于 firing 状态的告警（不含规则定义）。"
    parameters = {"type": "object", "properties": {}, "required": []}

    def __init__(self, client: PrometheusClient | None = None) -> None:
        self.client = client or PrometheusClient()

    async def _run(self) -> ToolResult:
        payload = await self.client.alerts()
        alerts = (payload.get("data") or {}).get("alerts", [])
        rows = [
            {
                "name": a.get("labels", {}).get("alertname"),
                "state": a.get("state"),
                "severity": a.get("labels", {}).get("severity"),
                "asset_id": a.get("labels", {}).get("asset_id"),
                "service": a.get("labels", {}).get("service"),
                "summary": (a.get("annotations") or {}).get("summary", "")[:160],
                "active_at": a.get("activeAt"),
            }
            for a in alerts
        ]
        return ToolResult(ok=True, data={"count": len(rows), "alerts": rows})
