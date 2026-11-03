"""状态总览：把散在 Prometheus 里的几个关键指标聚成一次响应。

为什么不直接嵌 Grafana：
- 平台要展示的是"agent 关心什么"，不是 Grafana 那三十个小图；
- 嵌入意味着平台永远依赖 Grafana 在线，它挂了你就白屏；
- 自己查一次 PromQL，前端就多一个稳定数据源。

所有查询都做容错：Prometheus 挂了，页面应该显示"数据不可用"，而不是整个 500。
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.config import get_settings
from tools.prometheus import PrometheusClient

# 面板用 1 分钟窗口：要灵敏，能反映正在发生的故障。
# 告警规则仍是 2 分钟（见 rules.yml）——告警要稳，避免抖动误报。
# 这是两个不同的用途，窗口长度不该一致。
CPU_Q = '100-(avg(rate(node_cpu_seconds_total{mode="idle"}[1m]))*100)'
MEM_Q = "(1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes) * 100"
DISK_Q = (
    '(1 - node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}'
    ' / node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}) * 100'
)
UPTIME_Q = "time() - node_boot_time_seconds"


async def _scalar(client: PrometheusClient, promql: str) -> float | None:
    try:
        payload = await client.query(promql)
        result = (payload.get("data") or {}).get("result") or []
        if not result:
            return None
        return round(float(result[0]["value"][1]), 2)
    except Exception:
        return None


def _grade(cpu: float | None, mem: float | None, disk: float | None, down: int) -> str:
    """把指标压成一个总体健康度，前端只认三档。"""
    if down > 0:
        return "critical"
    values = [v for v in (cpu, mem, disk) if v is not None]
    if not values:
        return "unknown"
    if (cpu or 0) > 90 or (mem or 0) > 90 or (disk or 0) > 90:
        return "critical"
    if (cpu or 0) > 75 or (mem or 0) > 85 or (disk or 0) > 80:
        return "warning"
    return "ok"


async def build_overview() -> dict[str, Any]:
    settings = get_settings()
    client = PrometheusClient()

    cpu, mem, disk, uptime, targets_payload, alerts_payload = await asyncio.gather(
        _scalar(client, CPU_Q),
        _scalar(client, MEM_Q),
        _scalar(client, DISK_Q),
        _scalar(client, UPTIME_Q),
        client.targets(),
        client.alerts(),
        return_exceptions=True,
    )

    targets_raw = []
    if isinstance(targets_payload, dict):
        targets_raw = (targets_payload.get("data") or {}).get("activeTargets", [])
    down = [t for t in targets_raw if t.get("health") != "up"]

    alerts_raw = []
    if isinstance(alerts_payload, dict):
        alerts_raw = (alerts_payload.get("data") or {}).get("alerts", [])

    alerts = [
        {
            "name": a.get("labels", {}).get("alertname"),
            "severity": a.get("labels", {}).get("severity", "unknown"),
            "summary": (a.get("annotations") or {}).get("summary", ""),
            "state": a.get("state"),
        }
        for a in alerts_raw
    ]

    grade = _grade(cpu, mem, disk, len(down))

    return {
        "ts": int(time.time()),
        "grade": grade,
        "online_hosts": len({t.get("labels", {}).get("instance") for t in targets_raw if t.get("health") == "up" and t.get("labels", {}).get("job") in {"node", "node-exporter"}}) if isinstance(targets_payload, dict) else None,
        "alerts_available": isinstance(alerts_payload, dict),
        "host": {
            "cpu_percent": cpu,
            "mem_percent": mem,
            "disk_percent": disk,
            "uptime_s": int(uptime) if isinstance(uptime, (int, float)) else None,
        },
        "targets": {
            "total": len(targets_raw),
            "down": len(down),
            "down_list": [
                {"job": t.get("labels", {}).get("job"), "instance": t.get("labels", {}).get("instance")}
                for t in down
            ],
        },
        "alerts": alerts,
        "sources": {
            "prometheus": settings.prometheus_url,
            "grafana": "见 SSH 隧道 127.0.0.1:3000",
        },
        # 值班台侧栏展示真实落盘目录，避免前端写死
        "tickets_dir": settings.tickets_dir,
    }


async def build_history(instance: str = "") -> dict:
    """服务端查询真实时间序列；无数据不补点。"""
    import json
    import math
    end = time.time()
    client = PrometheusClient()
    matcher = "instance=" + json.dumps(instance) if instance else ""
    cpu = '100-avg(rate(node_cpu_seconds_total{mode="idle"' + ("," + matcher if matcher else "") + '}[5m]))*100'
    mem = '(1-node_memory_MemAvailable_bytes{' + matcher + '}/node_memory_MemTotal_bytes{' + matcher + '})*100'
    disk_match = 'mountpoint="/",fstype!~"tmpfs|overlay"' + ("," + matcher if matcher else "")
    disk = '(1-node_filesystem_avail_bytes{' + disk_match + '}/node_filesystem_size_bytes{' + disk_match + '})*100'
    queries = {"cpu": cpu, "memory": mem, "disk": disk, "up": "up{" + matcher + "}"}
    values = await asyncio.gather(*(client.query_range(q, end-3600, end, "60s") for q in queries.values()), return_exceptions=True)
    series = {}
    for name, value in zip(queries, values):
        if isinstance(value, Exception):
            series[name] = {"available": False, "series": [], "reason": "监控查询失败"}
            continue
        rows = []
        for row in value.get("data", {}).get("result", []):
            points = [[float(t), float(v) if math.isfinite(float(v)) else None] for t, v in row.get("values", [])]
            rows.append({"labels": row.get("metric", {}), "points": points})
        series[name] = {"available": bool(rows), "series": rows}
    return {"source": "prometheus", "instance": instance, "start": end-3600, "end": end, "metrics": series}
