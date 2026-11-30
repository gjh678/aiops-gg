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


# 按 instance 分组：一台机器一条序列。
# 用 `by (instance)` 而不是不带聚合，是因为 node_exporter 还有 cpu 分核、磁盘多挂载点，
# 不分组会返回一堆序列，前端无法直接对上"一台机器一行"。
#
# job="node" 限定：主机资源只认 node-exporter 这一个 job。
# 没有这个限定，任何"顺带暴露 node_* 指标"的旁路目标（比如演示用的
# demo-unreachable）会让内存/磁盘多出一条序列，页面上就多画一张图。
_NODE = 'job=~"node|node-vm|assets-hosts"'
CPU_BY_HOST = '100-(avg by (instance) (rate(node_cpu_seconds_total{mode="idle",' + _NODE + '}[1m]))*100)'
# 内存/磁盘/uptime 这两个指标本身就带 instance label，向量运算会自然保留，不需要 by。
MEM_BY_HOST = '100 * (1 - (node_memory_MemAvailable_bytes{' + _NODE + '} / node_memory_MemTotal_bytes{' + _NODE + '}))'
DISK_BY_HOST = (
    '(1 - node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay",' + _NODE + '}'
    ' / node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|overlay",' + _NODE + '}) * 100'
)
UPTIME_BY_HOST = 'time() - node_boot_time_seconds{' + _NODE + '}'


async def _vector(client: PrometheusClient, promql: str) -> dict[str, float]:
    """查询一个按 instance 分组的表达式，返回 {instance: 数值}。

    与 `_scalar` 的区别：那个只取第一条，多主机场景下会把不同机器混成一个数。
    """
    try:
        payload = await client.query(promql)
        result = (payload.get("data") or {}).get("result") or []
        out: dict[str, float] = {}
        for row in result:
            inst = (row.get("metric") or {}).get("instance")
            if not inst:
                continue
            try:
                out[inst] = round(float(row["value"][1]), 2)
            except (KeyError, IndexError, ValueError, TypeError):
                continue
        return out
    except Exception:
        return {}


async def build_overview() -> dict[str, Any]:
    settings = get_settings()
    client = PrometheusClient()

    cpu_map, mem_map, disk_map, uptime_map, targets_payload, alerts_payload = await asyncio.gather(
        _vector(client, CPU_BY_HOST),
        _vector(client, MEM_BY_HOST),
        _vector(client, DISK_BY_HOST),
        _vector(client, UPTIME_BY_HOST),
        client.targets(),
        client.alerts(),
        return_exceptions=True,
    )
    for name, val in (("cpu", cpu_map), ("mem", mem_map), ("disk", disk_map), ("uptime", uptime_map)):
        if not isinstance(val, dict):
            if name == "cpu":
                cpu_map = {}
            elif name == "mem":
                mem_map = {}
            elif name == "disk":
                disk_map = {}
            else:
                uptime_map = {}

    targets_raw = []
    if isinstance(targets_payload, dict):
        targets_raw = (targets_payload.get("data") or {}).get("activeTargets", [])
    down_targets = [t for t in targets_raw if t.get("health") != "up"]
    down_instances = {
        t.get("labels", {}).get("instance") for t in down_targets if t.get("labels", {}).get("instance")
    }

    alerts_raw = []
    if isinstance(alerts_payload, dict):
        alerts_raw = (alerts_payload.get("data") or {}).get("alerts", [])

    alerts = [
        {
            "name": a.get("labels", {}).get("alertname"),
            "severity": a.get("labels", {}).get("severity", "unknown"),
            "summary": (a.get("annotations") or {}).get("summary", ""),
            "state": a.get("state"),
            "instance": a.get("labels", {}).get("instance", ""),
        }
        for a in alerts_raw
    ]

    # 主机集合 = 有指标的 ∪ 已知的 node target（后者保证 down 的机器也能显示出来）
    node_instances = {
        t.get("labels", {}).get("instance")
        for t in targets_raw
        if t.get("labels", {}).get("job") in {"node", "node-exporter", "node_exporter"}
        and t.get("labels", {}).get("instance")
    }
    all_instances = set(cpu_map) | set(mem_map) | set(disk_map) | set(uptime_map) | node_instances

    hosts = []
    for inst in sorted(all_instances):
        cpu = cpu_map.get(inst)
        mem = mem_map.get(inst)
        disk = disk_map.get(inst)
        up = uptime_map.get(inst)
        is_down = inst in down_instances
        hosts.append(
            {
                "instance": inst,
                "hostname": inst.split(":")[0],
                "cpu_percent": cpu,
                "mem_percent": mem,
                "disk_percent": disk,
                "uptime_s": int(up) if isinstance(up, (int, float)) else None,
                "grade": "critical" if is_down else _grade(cpu, mem, disk, 0),
                "down": is_down,
                "alert_count": sum(1 for a in alerts if a.get("instance") == inst),
            }
        )

    # 总体健康度取最差的
    order = {"critical": 3, "warning": 2, "ok": 1, "unknown": 0}
    if not hosts:
        overall = "unknown"
    else:
        worst = max(hosts, key=lambda h: order.get(h["grade"], 0))
        overall = worst["grade"]
    if down_targets:
        overall = "critical"

    # 单机平均（向后兼容：老前端只读 host / grade）
    def _avg(key: str) -> float | None:
        vals = [h[key] for h in hosts if h[key] is not None]
        return round(sum(vals) / len(vals), 2) if vals else None

    return {
        "ts": int(time.time()),
        "grade": overall,
        "host_count": len(hosts),
        # 兼容字段：老页面（工作台）读的是 online_hosts，
        # 我改成 hosts 数组时把它删了，导致工作台显示「在线主机 未知」。
        "online_hosts": sum(1 for h in hosts if not h["down"]),
        "hosts": hosts,
        "alerts_available": isinstance(alerts_payload, dict),
        "host": {
            "cpu_percent": _avg("cpu_percent"),
            "mem_percent": _avg("mem_percent"),
            "disk_percent": _avg("disk_percent"),
            "uptime_s": hosts[0]["uptime_s"] if hosts else None,
        },
        "targets": {
            "total": len(targets_raw),
            "down": len(down_targets),
            "down_list": [
                {"job": t.get("labels", {}).get("job"), "instance": t.get("labels", {}).get("instance")}
                for t in down_targets
            ],
            # 状态总览卡片点开用：完整 activeTargets，按 job/instance 排序
            "items": [
                {
                    "job": t.get("labels", {}).get("job", ""),
                    "instance": t.get("labels", {}).get("instance", ""),
                    "health": t.get("health", "unknown"),
                    "scrape_url": t.get("scrapeUrl", ""),
                    "last_scrape": t.get("lastScrape", ""),
                    "last_error": str(t.get("lastError") or "")[:200],
                }
                for t in sorted(
                    targets_raw,
                    key=lambda x: (
                        str(x.get("labels", {}).get("job", "")),
                        str(x.get("labels", {}).get("instance", "")),
                    ),
                )
            ],
        },
        "alerts": alerts,
        "sources": {
            "prometheus": settings.prometheus_url,
            "grafana": "见 SSH 隧道 127.0.0.1:3000",
        },
        "tickets_dir": settings.tickets_dir,
    }


async def build_history(instance: str = "") -> dict:
    """服务端查询真实时间序列；无数据不补点。

    主机资源一律限定 job="node"：旁路目标（演示容器）也可能暴露 node_* 指标，
    不限定就会在页面上多画一条线。历史样本同理——它们还躺在 TSDB 的 1 小时窗口里。
    """
    import json
    import math
    end = time.time()
    client = PrometheusClient()
    scope = 'job=~"node|node-vm|assets-hosts"'
    if instance:
        scope += ",instance=" + json.dumps(instance)
    cpu = '100-avg by (instance) (rate(node_cpu_seconds_total{mode="idle",' + scope + '}[5m]))*100'
    mem = '(1-node_memory_MemAvailable_bytes{' + scope + '}/node_memory_MemTotal_bytes{' + scope + '})*100'
    disk_match = 'mountpoint="/",fstype!~"tmpfs|overlay",' + scope
    disk = '(1-node_filesystem_avail_bytes{' + disk_match + '}/node_filesystem_size_bytes{' + disk_match + '})*100'
    queries = {"cpu": cpu, "memory": mem, "disk": disk, "up": "up{" + scope + "}"}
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
        # 同一实例可能被多个 job 抓到（node / assets-hosts）：只留点数最多的一条
        best = {}
        for r in rows:
            key = r["labels"].get("instance") or ""
            if key not in best or len(r["points"]) > len(best[key]["points"]):
                best[key] = r
        rows = sorted(best.values(), key=lambda x: len(x["points"]), reverse=True)[:2]
        series[name] = {"available": bool(rows), "series": rows}
    return {"source": "prometheus", "instance": instance, "start": end-3600, "end": end, "metrics": series}
