# -*- coding: utf-8 -*-
"""资产台账与服务器一键接入 API。

核心链路：
- 前端创建“待激活资产”，返回一次性注册 token + 安装命令；
- 新服务器执行 onboard_server.sh，安装 node-exporter 后凭 token 自注册；
- 注册成功写入 assets.json、重建 file_sd，Prometheus 30 秒内自动发现。

资产目录仍是唯一事实源；token 只存摘要，不能复用平台主 ACCESS_TOKEN。
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from app import assets as assets_mod
from app.auth import require_access
from app.config import get_settings
from app.identity import Identity, get_identity
from app.llm_runtime import get_runtime
from app.onboarding import get_onboarding_store

router = APIRouter(prefix="/api/assets", tags=["assets"], dependencies=[Depends(require_access)])
public_router = APIRouter(prefix="/api/assets", tags=["assets"])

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


class OnboardCreate(BaseModel):
    asset_id: str = Field(min_length=3, max_length=64, pattern=r"^[a-z0-9][a-z0-9-]{2,63}$")
    hostname: str = Field(min_length=1, max_length=120)
    mgmt_ip: str = Field(min_length=1, max_length=64)
    env: str = Field(default="prod", pattern=r"^(prod|staging|lab)$")
    site: str = Field(default="default", min_length=1, max_length=80)
    owner: str = Field(default="", max_length=80)
    platform: str = Field(default="linux", max_length=40)
    exporter_port: int = Field(default=9100, ge=1, le=65535)
    exporter_target: str = Field(default="", max_length=200)
    kind: str = Field(default="host", pattern=r"^(host|network)$")


class RegisterBody(BaseModel):
    token: str = Field(min_length=20, max_length=200)
    asset_id: str = Field(min_length=3, max_length=64)
    mgmt_ip: str = Field(default="", max_length=64)
    exporter_target: str = Field(default="", max_length=200)
    node_exporter_version: str = Field(default="", max_length=40)


def _asset_payload(body: OnboardCreate) -> dict[str, Any]:
    return {
        "asset_id": body.asset_id,
        "hostname": body.hostname,
        "mgmt_ip": body.mgmt_ip,
        "env": body.env,
        "site": body.site,
        "owner": body.owner,
        "platform": body.platform,
        "exporter_port": body.exporter_port,
        "exporter_target": body.exporter_target,
        "kind": body.kind,
    }


def _validate_single_asset(asset: dict[str, Any]) -> None:
    try:
        assets_mod.Registry.from_dict({"assets": [asset], "services": []})
        assets_mod.validate_exporter_target(str(asset.get("exporter_target") or ""), str(asset.get("asset_id")))
    except assets_mod.AssetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _existing_asset_ids() -> set[str]:
    try:
        return {a.asset_id for a in assets_mod.Registry.load(get_settings().assets_path).assets}
    except assets_mod.AssetError:
        raise HTTPException(status_code=500, detail="资产目录不合法，无法创建接入任务")


@router.get("")
def list_assets(reg: assets_mod.Registry = Depends(get_registry)) -> dict[str, Any]:
    return {
        "summary": reg.summary(),
        "assets": [a.to_dict() for a in reg.assets],
        "services": [s.to_dict() for s in reg.services],
    }


@router.get("/status")
def onboarding_status(
    reg: assets_mod.Registry = Depends(get_registry),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    pending = [
        item for item in get_onboarding_store().list_for_tenant(identity.tenant_id)
        if item.get("status") == "pending"
    ]
    try:
        llm_configured = bool(get_runtime().key_configured())
    except Exception:
        llm_configured = False
    summary = reg.summary()
    return {
        "first_run": summary["assets"] == 0,
        "assets_count": summary["assets"],
        "services_count": summary["services"],
        "pending_count": len(pending),
        "llm_configured": llm_configured,
        "tour_available": summary["assets"] > 0,
    }


@router.post("/onboarding", status_code=status.HTTP_201_CREATED)
def create_onboarding(
    body: OnboardCreate,
    request: Request,
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    if identity.role not in {"owner", "admin"}:
        raise HTTPException(status_code=403, detail="只有 owner/admin 可以添加服务器")
    asset = _asset_payload(body)
    _validate_single_asset(asset)
    existing = _existing_asset_ids()
    if body.asset_id in existing:
        raise HTTPException(status_code=409, detail=f"asset_id 已存在：{body.asset_id}")

    store = get_onboarding_store()
    pending = {
        item["asset"].get("asset_id")
        for item in store.list_for_tenant(identity.tenant_id)
        if item.get("status") == "pending"
    }
    if body.asset_id in pending:
        raise HTTPException(status_code=409, detail=f"asset_id 已在待激活列表：{body.asset_id}")

    record = store.create(tenant_id=identity.tenant_id, user_id=identity.user_id, asset=asset)
    base = str(request.base_url).rstrip("/")
    platform_host = urlsplit(base).hostname or ""
    script_url = f"{base}/api/assets/onboard-script"
    command = (
        f"curl -fsSL {shlex.quote(script_url)} -o /tmp/onboard_server.sh && "
        f"sudo bash /tmp/onboard_server.sh --platform {shlex.quote(base)} "
        f"--register-token {shlex.quote(record['token'])} --asset-id {shlex.quote(body.asset_id)}"
    )
    if body.exporter_target:
        command += f" --exporter-target {shlex.quote(body.exporter_target)}"
    # 平台地址是 IPv4 时，顺便只放行平台访问 exporter，避免用户再手工开防火墙。
    if platform_host.count(".") == 3 and all(part.isdigit() for part in platform_host.split(".")):
        command += f" --allow-from {shlex.quote(platform_host)}"
    return {
        "onboarding": {**record, "command": command},
        "command": command,
        "script_url": script_url,
    }


@router.get("/onboarding")
def list_onboarding(
    limit: int = 50,
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    rows = get_onboarding_store().list_for_tenant(identity.tenant_id, limit=limit)
    return {"count": len(rows), "onboardings": rows}


@router.post("/onboarding/{onboarding_id}/cancel")
def cancel_onboarding(
    onboarding_id: str,
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    if not get_onboarding_store().cancel(onboarding_id):
        raise HTTPException(status_code=404, detail="待激活任务不存在或已处理")
    return {"ok": True, "cancelled": onboarding_id}


@public_router.get("/onboard-script")
def onboard_script() -> FileResponse:
    script = Path(__file__).resolve().parents[2] / "scripts" / "onboard_server.sh"
    if not script.is_file():
        raise HTTPException(status_code=404, detail="onboard_server.sh 不存在")
    return FileResponse(script, media_type="text/x-shellscript", filename="onboard_server.sh")


@public_router.post("/register")
def register_server(body: RegisterBody) -> dict[str, Any]:
    """新服务器用一次性 token 自注册；不需要也不接受平台主 access token。"""
    store = get_onboarding_store()
    record = store.find_by_token(body.token)
    if record is None:
        raise HTTPException(status_code=401, detail="注册 token 无效、已使用或已过期")
    asset = dict(record.get("asset") or {})
    if asset.get("asset_id") != body.asset_id:
        raise HTTPException(status_code=400, detail="注册 token 与 asset_id 不匹配")

    # 脚本可以回传实际 exporter 地址；仍限制为 host:port，避免任意目标注入。
    if body.exporter_target and not asset.get("exporter_target"):
        try:
            assets_mod.validate_exporter_target(body.exporter_target, body.asset_id)
        except assets_mod.AssetError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        asset["exporter_target"] = body.exporter_target

    try:
        reg = assets_mod.append_asset(get_settings().assets_path, asset)
        reg.write_file_sd(get_settings().file_sd_dir)
    except assets_mod.AssetError as exc:
        store.fail(record["id"], str(exc))
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        store.fail(record["id"], str(exc))
        raise HTTPException(status_code=500, detail=f"注册失败：{exc}") from exc

    global _registry
    _registry = reg
    store.activate(record["id"])
    target = asset.get("exporter_target") or f"{asset.get('mgmt_ip')}:{asset.get('exporter_port', 9100)}"
    return {
        "ok": True,
        "asset_id": body.asset_id,
        "status": "active",
        "exporter_target": target,
        "node_exporter_version": body.node_exporter_version,
        "message": "已注册；Prometheus file_sd 会在 30 秒内自动发现",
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
