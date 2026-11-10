"""只读运行时观测：给系统助手提供服务器快照与受限端口探测。

边界：
- 只读；不执行 shell，不读日志，不做写操作。
- 端口只允许探测 settings.chat_probe_hosts 中的精确主机，默认仅本机回环地址。
- 端口必须由用户问题显式给出，单次最多 8 个，连接超时 1.2 秒。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.overview import build_overview

MAX_PORTS = 8
_STATUS_WORDS = re.compile(
    r"服务器|主机|端口|服务|在线|状态|告警|CPU|内存|磁盘|负载|运行时长|target|prometheus|接口",
    re.IGNORECASE,
)


def _read_text(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _meminfo() -> tuple[int, int]:
    total = available = 0
    for line in _read_text("/proc/meminfo").splitlines():
        if line.startswith("MemTotal:"):
            total = int(line.split()[1]) * 1024
        elif line.startswith("MemAvailable:"):
            available = int(line.split()[1]) * 1024
    return total, available


def _uptime_s() -> int | None:
    value = _read_text("/proc/uptime").split()
    try:
        return int(float(value[0]))
    except (IndexError, ValueError):
        return None


def _loadavg() -> tuple[str, str, str] | None:
    value = _read_text("/proc/loadavg").split()
    if len(value) < 3:
        return None
    return value[0], value[1], value[2]


def _listening_ports() -> list[int]:
    """从 /proc/net/tcp{,6} 读取 LISTEN 端口，不依赖 ss/netstat。"""
    ports: set[int] = set()
    for name in ("tcp", "tcp6"):
        for line in _read_text(f"/proc/net/{name}").splitlines()[1:]:
            fields = line.split()
            if len(fields) < 4 or fields[3] != "0A":  # 0A = TCP_LISTEN
                continue
            try:
                _, port_hex = fields[1].rsplit(":", 1)
                port = int(port_hex, 16)
            except (ValueError, IndexError):
                continue
            if 0 < port <= 65535:
                ports.add(port)
    return sorted(ports)


def _parse_ports(question: str) -> list[int]:
    """只从“端口/port”附近取数字，避免把日期、版本号误当端口。"""
    found: list[int] = []
    pattern = re.compile(
        r"(?:端口|port)\s*[:：]?\s*(\d{1,5})|(\d{1,5})\s*(?:号)?\s*(?:端口|port)",
        re.IGNORECASE,
    )
    for match in pattern.finditer(question or ""):
        raw = match.group(1) or match.group(2)
        if not raw:
            continue
        port = int(raw)
        if 1 <= port <= 65535 and port not in found:
            found.append(port)
    return found[:MAX_PORTS]


def _allowed_hosts() -> set[str]:
    raw = get_settings().chat_probe_hosts
    return {item.strip().lower() for item in raw.split(",") if item.strip()}


def check_tcp(host: str, port: int) -> dict[str, Any]:
    """检查一个 TCP 端口；host 必须命中服务端 allowlist。"""
    settings = get_settings()
    if host.strip().lower() not in _allowed_hosts():
        return {"host": host, "port": port, "open": False, "error": "目标主机不在只读探测白名单中"}
    if not 1 <= int(port) <= 65535:
        return {"host": host, "port": port, "open": False, "error": "端口必须在 1-65535 之间"}

    started = time.perf_counter()
    try:
        with socket.create_connection((host, int(port)), timeout=settings.chat_probe_timeout_s):
            return {
                "host": host,
                "port": int(port),
                "open": True,
                "latency_ms": round((time.perf_counter() - started) * 1000, 1),
                "error": None,
            }
    except OSError as exc:
        return {
            "host": host,
            "port": int(port),
            "open": False,
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
            "error": type(exc).__name__,
        }


def _configured_ports() -> list[int]:
    """从 assets.json 读取服务端口，作为“当前配置端口”展示，不做网络探测。"""
    try:
        data = json.loads(Path(get_settings().assets_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    ports: set[int] = set()
    for item in data.get("services", []):
        try:
            port = int(item.get("port") or 0)
        except (TypeError, ValueError):
            continue
        if 1 <= port <= 65535:
            ports.add(port)
    return sorted(ports)


def _format_overview(overview: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    hosts = overview.get("hosts") or []
    targets = overview.get("targets") or {}
    alerts = overview.get("alerts") or []
    if hosts:
        host_bits = []
        for host in hosts[:5]:
            name = host.get("hostname") or host.get("instance") or "未知主机"
            host_bits.append(
                f"{name}: CPU {host.get('cpu_percent', '?')}% / 内存 {host.get('mem_percent', '?')}% / "
                f"磁盘 {host.get('disk_percent', '?')}% / {'down' if host.get('down') else 'up'}"
            )
        lines.append("Prometheus 主机：" + "；".join(host_bits))
    else:
        lines.append("Prometheus 主机：当前没有可用的 node-exporter 数据")
    lines.append(
        f"采集目标：共 {targets.get('total', 0)} 个，异常 {targets.get('down', 0)} 个；"
        f"当前 firing 告警 {len(alerts)} 条"
    )
    if targets.get("down_list"):
        down = [
            f"{x.get('job') or '?'}@{x.get('instance') or '?'}"
            for x in targets["down_list"][:5]
        ]
        lines.append("异常目标：" + "，".join(down))
    return lines


async def build_runtime_context(question: str) -> str:
    """生成给模型看的只读运行上下文。任何探测失败都只降级，不影响聊天。"""
    settings = get_settings()
    lines = [f"【运行时观测】采集时间：{datetime.now().astimezone().isoformat(timespec='seconds')}"]

    try:
        total, available = _meminfo()
        mem_pct = round((1 - available / total) * 100, 1) if total else None
        disk = shutil.disk_usage("/")
        disk_pct = round((1 - disk.free / disk.total) * 100, 1) if disk.total else None
        load = _loadavg()
        lines.extend(
            [
                f"本机：{socket.gethostname()}；运行时长：{_uptime_s() or '未知'} 秒",
                f"负载：{', '.join(load) if load else '未知'}；内存：{mem_pct if mem_pct is not None else '未知'}%；"
                f"根分区：{disk_pct if disk_pct is not None else '未知'}%",
            ]
        )
    except (OSError, ValueError):
        lines.append("本机资源：采集失败")

    listening = _listening_ports()
    lines.append("本机 LISTEN 端口：" + (", ".join(map(str, listening)) if listening else "未读取到"))

    configured = _configured_ports()
    if configured:
        lines.append("assets.json 配置的服务端口：" + ", ".join(map(str, configured)))

    if _STATUS_WORDS.search(question or ""):
        try:
            overview = await asyncio.wait_for(build_overview(), timeout=4.0)
            lines.extend(_format_overview(overview))
        except Exception:
            lines.append("Prometheus 概览：查询超时或未配置，暂时无法读取")

    ports = _parse_ports(question)
    if ports:
        checks = [check_tcp("127.0.0.1", port) for port in ports]
        parts = []
        for item in checks:
            if item.get("open"):
                parts.append(f"{item['port']} 开放（{item.get('latency_ms')}ms）")
            else:
                parts.append(f"{item['port']} 不可达（{item.get('error') or '未知'}）")
        lines.append("本次端口检测（仅 127.0.0.1）：" + "；".join(parts))
    elif _STATUS_WORDS.search(question or "") and "端口" in (question or ""):
        lines.append("本次未指定具体端口；如需检测，请写“检测 8000 端口”")

    return "\n".join(lines)
