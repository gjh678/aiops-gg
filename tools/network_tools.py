# -*- coding: utf-8 -*-
"""P1-2 网络路径只读探针。

应用处理时间正常但依赖调用延迟高时，嫌疑在网络/DNS。本工具用 docker exec 跑只读命令：
tc qdisc show（检测 netem 延迟/丢包注入）、/proc/net/dev（接口错误/丢包计数）、
getent hosts（DNS 解析耗时）。每项 best-effort：命令不存在就标 unavailable，不阻断其余检查。
只读，不做任何写操作。
"""
from __future__ import annotations

import re
import time
from typing import Any

from tools.base import BaseTool, ToolResult
from tools.docker_tools import _run_cmd

_CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
_DELAY_UNIT = {"ms": 1.0, "us": 0.001, "s": 1000.0}


def parse_tc_qdisc(text: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("qdisc"):
            continue
        parts = line.split()
        kind = parts[1] if len(parts) > 1 else ""
        delay = None
        dm = re.search(r"delay ([0-9.]+)(ms|us|s)", line)
        if dm:
            delay = float(dm.group(1)) * _DELAY_UNIT[dm.group(2)]
        loss = None
        lm = re.search(r"loss ([0-9.]+)%", line)
        if lm:
            loss = float(lm.group(1))
        out.append({"kind": kind, "delay_ms": delay, "loss_pct": loss})
    return out


def parse_proc_net_dev(text: str) -> dict[str, dict[str, int]]:
    stats: dict[str, dict[str, int]] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        name, _, rest = line.partition(":")
        name = name.strip()
        parts = rest.split()
        if len(parts) < 16:
            continue
        try:
            stats[name] = {
                "rx_errors": int(parts[2]), "rx_dropped": int(parts[3]),
                "tx_errors": int(parts[10]), "tx_dropped": int(parts[11]),
            }
        except ValueError:
            continue
    return stats


def assess_network(
    qdiscs: list[dict[str, Any]], iface_stats: dict[str, dict[str, int]],
    dns_ms: float | None = None, *, dns_baseline_ms: float = 50.0,
) -> dict[str, Any]:
    flags: list[str] = []
    netem = [q for q in qdiscs if q.get("kind") == "netem" and (q.get("delay_ms") or q.get("loss_pct"))]
    if netem:
        flags.append("netem_present")
    errs = sum(int(s.get("rx_errors", 0)) + int(s.get("tx_errors", 0)) for s in iface_stats.values())
    drops = sum(int(s.get("rx_dropped", 0)) + int(s.get("tx_dropped", 0)) for s in iface_stats.values())
    if errs > 0:
        flags.append("iface_errors")
    if dns_ms is not None and dns_baseline_ms > 0 and dns_ms > dns_baseline_ms * 5:
        flags.append("dns_slow")
    return {
        "netem": netem, "iface_errors": errs, "iface_drops": drops,
        "dns_ms": round(dns_ms, 2) if dns_ms is not None else None,
        "flags": flags, "healthy": not flags,
    }


class NetworkProbeTool(BaseTool):
    name = "network_probe"
    description = (
        "查容器网络路径：tc qdisc（netem 延迟/丢包注入）、/proc/net/dev 接口错误/丢包、"
        "DNS 解析耗时。用于区分应用慢与网络/DNS 慢。只读，命令缺失则标 unavailable。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "container": {"type": "string", "description": "目标容器名，默认 ms-carts", "default": "ms-carts"},
            "dns_target": {"type": "string", "description": "DNS 解析目标主机名，默认 ms-redis", "default": "ms-redis"},
        },
        "required": [],
    }

    async def _run(self, container: str = "ms-carts", dns_target: str = "ms-redis") -> ToolResult:
        if not _CONTAINER_RE.fullmatch(container):
            return ToolResult(ok=False, error=f"非法容器名：{container}")
        data: dict[str, Any] = {"container": container}

        code, out, _err = await _run_cmd(["docker", "exec", container, "tc", "qdisc", "show"])
        if code == 0:
            data["qdiscs"] = parse_tc_qdisc(out)
        else:
            data["qdiscs"] = []
            data["tc_unavailable"] = True

        code, out, _err = await _run_cmd(["docker", "exec", container, "cat", "/proc/net/dev"])
        iface = parse_proc_net_dev(out) if code == 0 else {}
        data["iface_stats"] = iface

        dns_ms = None
        if _HOST_RE.fullmatch(dns_target):
            started = time.perf_counter()
            code, _out, _err = await _run_cmd(["docker", "exec", container, "getent", "hosts", dns_target], timeout_s=10)
            elapsed = (time.perf_counter() - started) * 1000
            if code == 0:
                dns_ms = elapsed
            else:
                data["dns_unavailable"] = True
        data["dns_target"] = dns_target

        data.update(assess_network(data["qdiscs"], iface, dns_ms))
        return ToolResult(ok=True, data=data)