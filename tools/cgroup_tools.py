# -*- coding: utf-8 -*-
"""cgroup 内存证据工具。

OOM 告警最容易犯的错：把「谁在观测」当成「谁被 OOM」。
真正要看的是 cgroup v2 的 ``memory.events`` / ``memory.max`` / ``memory.current``：

- ``oom_kill`` > 0 的 cgroup 才是被内核杀过进程的对象；
- ``memory.max`` 接近 ``memory.current`` 说明它在限额边缘；
- Docker 容器还能通过 cgroup 名里的容器 ID 映射回容器名。

只读工具，不修改任何 cgroup。
"""
from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path
from typing import Any

from tools.base import BaseTool, ToolResult

_DOCKER_ID = re.compile(r"docker-([0-9a-f]{12,64})\.scope")


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _read_int(path: Path) -> int | None:
    text = _read_text(path)
    if not text or text == "max":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _read_events(path: Path) -> dict[str, int]:
    events: dict[str, int] = {}
    for line in _read_text(path).splitlines():
        key, _, value = line.partition(" ")
        if not key or not value:
            continue
        try:
            events[key] = int(value.strip())
        except ValueError:
            continue
    return events


def _container_names() -> dict[str, str]:
    """容器 ID 前 12 位 → 容器名；docker 不可用时返回空表。"""
    try:
        proc = subprocess.run(
            ["docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"],
            capture_output=True, text=True, timeout=5,
        )
    except Exception:  # noqa: BLE001
        return {}
    names: dict[str, str] = {}
    for line in (proc.stdout or "").splitlines():
        cid, _, name = line.partition(" ")
        if cid and name:
            names[cid[:12]] = name.strip()
    return names


def _scan_v2(root: Path, limit: int, unit: str) -> list[dict[str, Any]]:
    names = _container_names()
    items: list[dict[str, Any]] = []
    for events_path in sorted(root.glob("system.slice/*/memory.events")):
        cg = events_path.parent
        name = cg.name
        events = _read_events(events_path)
        match = _DOCKER_ID.search(name)
        container = names.get(match.group(1)[:12]) if match else None
        item = {
            "cgroup": name,
            "path": str(cg),
            "container": container,
            "memory_current": _read_int(cg / "memory.current"),
            "memory_max": _read_int(cg / "memory.max"),
            "memory_peak": _read_int(cg / "memory.peak"),
            "events": events,
            "oom": events.get("oom", 0),
            "oom_kill": events.get("oom_kill", 0),
            "oom_group_kill": events.get("oom_group_kill", 0),
        }
        if unit and unit.lower() not in name.lower() and unit.lower() not in (container or "").lower():
            continue
        items.append(item)
    return items


def _scan_v1(root: Path, limit: int, unit: str) -> list[dict[str, Any]]:
    base = root / "memory"
    names = _container_names()
    items: list[dict[str, Any]] = []
    for oom_path in sorted(base.glob("system.slice/*/memory.oom_control")):
        cg = oom_path.parent
        name = cg.name
        match = _DOCKER_ID.search(name)
        container = names.get(match.group(1)[:12]) if match else None
        usage = _read_int(cg / "memory.usage_in_bytes")
        limit_bytes = _read_int(cg / "memory.limit_in_bytes")
        control = _read_events(oom_path)
        item = {
            "cgroup": name,
            "path": str(cg),
            "container": container,
            "memory_current": usage,
            "memory_max": limit_bytes,
            "memory_peak": None,
            "events": control,
            "oom": control.get("under_oom", 0),
            "oom_kill": 0,
            "oom_group_kill": 0,
        }
        if unit and unit.lower() not in name.lower() and unit.lower() not in (container or "").lower():
            continue
        items.append(item)
    return items


class CgroupMemoryTool(BaseTool):
    name = "cgroup_memory"
    description = (
        "读取 cgroup 的 memory.events / memory.max / memory.current，定位是哪个 cgroup 发生了 OOM Kill。"
        "遇到 OOMKillDetected 告警时必须先调用它：oom_kill > 0 的 cgroup 才是被内核杀过进程的对象。"
        "可传 unit 只查某个服务或容器（如 drill-oom、ms-carts）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "unit": {
                "type": "string",
                "description": "可选：只查名称包含该字符串的 cgroup / 容器，例如 drill-oom 或 ms-carts",
                "default": "",
            },
            "limit": {
                "type": "integer",
                "description": "返回条数上限，默认 20",
                "default": 20,
                "minimum": 1,
                "maximum": 100,
            },
        },
        "required": [],
    }

    def __init__(self, root: str | Path | None = None) -> None:
        self.root = Path(root or "/sys/fs/cgroup")

    async def _run(self, unit: str = "", limit: int = 20) -> ToolResult:
        if not self.root.exists():
            return ToolResult(ok=False, error=f"cgroup 根目录不存在：{self.root}")

        version = 2 if (self.root / "cgroup.controllers").exists() else 1
        scan = _scan_v2 if version == 2 else _scan_v1
        # 扫描涉及大量小文件，放到线程里，避免阻塞事件循环
        items = await asyncio.to_thread(scan, self.root, limit, unit)

        items.sort(
            key=lambda x: (x.get("oom_kill") or 0, x.get("oom") or 0, x.get("memory_current") or 0),
            reverse=True,
        )
        items = items[:limit]
        hit = [x for x in items if (x.get("oom_kill") or 0) > 0 or (x.get("oom") or 0) > 0]
        return ToolResult(
            ok=True,
            data={
                "cgroup_version": version,
                "root": str(self.root),
                "unit_filter": unit,
                "count": len(items),
                "oom_hit_count": len(hit),
                "items": items,
                "note": (
                    "oom_kill > 0 表示该 cgroup 内发生过 OOM Kill；"
                    "memory.max 为 max 表示未设限额。监控组件不应被当作根因，除非它自己触发自监控告警。"
                ),
            },
        )
