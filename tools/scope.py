# -*- coding: utf-8 -*-
"""MCP 接入层的作用域（asset/service scope）。

为什么作用域要放在 MCP 层而不是工具内部：
- 同一个工具进程既服务"全量运维视图"，也可能被授权给"只看某台机器"的客户端；
  把过滤写在工具里会让工具变成两套语义，容易漏；
- MCP 是**进程边界**，在边界上统一裁掉越权数据，比在每个工具里各写一遍可靠。

作用域语法：``AIOPS_MCP_SCOPE=asset:host-vm-01,service:svc-orders``
- 为空 / 未设置 = 不启用（本地开发、单机演示）；
- 启用后：只返回标签里命中资产或服务的对象；没有归属标签的对象一律不返回（默认拒绝）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

ENV_SCOPE = "AIOPS_MCP_SCOPE"
ENV_SELF_ASSET = "AIOPS_SELF_ASSET_ID"
DEFAULT_SELF_ASSET = "host-vm-01"


@dataclass(frozen=True)
class Scope:
    assets: frozenset[str] = frozenset()
    services: frozenset[str] = frozenset()

    @property
    def enabled(self) -> bool:
        return bool(self.assets or self.services)

    @classmethod
    def parse(cls, raw: str | None) -> "Scope":
        assets: set[str] = set()
        services: set[str] = set()
        for part in (raw or "").replace(";", ",").split(","):
            item = part.strip()
            if not item:
                continue
            if ":" in item:
                kind, _, value = item.partition(":")
                kind, value = kind.strip().lower(), value.strip()
            else:
                # 不带前缀：按命名约定推断（svc-* 是服务，其余当资产）。
                # 约定优于报错——现场敲命令时少打前缀是常态。
                kind, value = ("service", item) if item.startswith("svc-") else ("asset", item)
            if not value:
                continue
            if kind in ("asset", "host"):
                assets.add(value)
            elif kind in ("service", "svc"):
                services.add(value)
        return cls(assets=frozenset(assets), services=frozenset(services))

    @classmethod
    def from_env(cls) -> "Scope":
        return cls.parse(os.environ.get(ENV_SCOPE))

    def allows_labels(self, labels: dict[str, Any]) -> bool:
        """没有归属标签 = 无法判定 = 拒绝（fail closed）。"""
        if not self.enabled:
            return True
        asset_id = labels.get("asset_id")
        service = labels.get("service")
        if asset_id and asset_id in self.assets:
            return True
        if service and service in self.services:
            return True
        return False

    def describe(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "assets": sorted(self.assets),
            "services": sorted(self.services),
        }


def self_asset_id() -> str:
    return os.environ.get(ENV_SELF_ASSET) or DEFAULT_SELF_ASSET


def filter_targets(data: dict[str, Any], scope: Scope) -> tuple[dict[str, Any], int]:
    if not scope.enabled:
        return data, 0
    rows = [r for r in data.get("targets", []) if scope.allows_labels(r)]
    dropped = len(data.get("targets", [])) - len(rows)
    down = [r for r in rows if r.get("health") != "up"]
    return {**data, "total": len(rows), "down": len(down), "targets": rows}, dropped


def filter_alerts(data: dict[str, Any], scope: Scope) -> tuple[dict[str, Any], int]:
    if not scope.enabled:
        return data, 0
    rows = [r for r in data.get("alerts", []) if scope.allows_labels(r)]
    dropped = len(data.get("alerts", [])) - len(rows)
    return {**data, "count": len(rows), "alerts": rows}, dropped


def filter_series(data: dict[str, Any], scope: Scope) -> tuple[dict[str, Any], int]:
    if not scope.enabled:
        return data, 0
    rows = [s for s in data.get("series", []) if scope.allows_labels(s.get("metric") or {})]
    dropped = len(data.get("series", [])) - len(rows)
    return {**data, "series_count": len(rows), "returned": len(rows), "series": rows}, dropped


def filter_logs(data: dict[str, Any], scope: Scope) -> tuple[dict[str, Any], int]:
    if not scope.enabled:
        return data, 0
    rows = [r for r in data.get("logs", []) if scope.allows_labels(r.get("labels") or {})]
    dropped = len(data.get("logs", [])) - len(rows)
    return {**data, "returned": len(rows), "logs": rows}, dropped
