# -*- coding: utf-8 -*-
"""资产台账 HTTP 接口（W1）。

只读为主；`/reload` 用于改完 assets.json 后热加载（不重启平台）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app import assets as assets_mod
from app.auth import require_access
from app.config import get_settings

router = APIRouter(prefix="/api/assets", tags=["assets"], dependencies=[Depends(require_access)])

_registry: assets_mod.Registry | None = None


def get_registry() -> assets_mod.Registry:
    """进程内单例；测试通过 dependency_overrides 注入。"""
    global _registry
    if _registry is None:
        try:
            _registry = assets_mod.Registry.load(get_settings().assets_path)
        except assets_mod.AssetError as exc:
            raise HTTPException(status_code=500, detail=f"资产目录不合法：{exc}") from exc
    return _registry


def reset_registry() -> None:
    global _registry
    _registry = None


@router.get("")
def list_assets(reg: assets_mod.Registry = Depends(get_registry)) -> dict[str, Any]:
    return {
        "summary": reg.summary(),
        "assets": [a.to_dict() for a in reg.assets],
        "services": [s.to_dict() for s in reg.services],
    }


@router.post("/reload")
def reload_assets(reg: assets_mod.Registry = Depends(get_registry)) -> dict[str, Any]:
    reset_registry()
    fresh = get_registry()
    return {"reloaded": True, "summary": fresh.summary()}


@router.get("/file-sd")
def file_sd(reg: assets_mod.Registry = Depends(get_registry)) -> dict[str, Any]:
    """渲染给 Prometheus file_sd 的目标列表（调试用，不落盘）。"""
    return {
        "hosts": reg.host_targets(),
        "services": reg.service_targets(),
        "snmp": reg.snmp_targets(),
        "probes_icmp": reg.probe_icmp_targets(),
        "probes_tcp": reg.probe_tcp_targets(),
    }


@router.get("/services/{service_id}")
def get_service(service_id: str, reg: assets_mod.Registry = Depends(get_registry)) -> dict[str, Any]:
    svc = reg.get_service(service_id)
    if not svc:
        raise HTTPException(status_code=404, detail=f"service 不存在：{service_id}")
    return svc.to_dict()


@router.get("/{asset_id}")
def get_asset(asset_id: str, reg: assets_mod.Registry = Depends(get_registry)) -> dict[str, Any]:
    asset = reg.get_asset(asset_id)
    if not asset:
        raise HTTPException(status_code=404, detail=f"asset 不存在：{asset_id}")
    return {**asset.to_dict(), "services": [s.to_dict() for s in reg.services_of(asset_id)]}
