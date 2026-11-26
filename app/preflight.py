"""确定性写操作预检；资产登记是目标身份的唯一来源。"""
from __future__ import annotations

import subprocess
from typing import Any

from app.assets import AssetError, Registry
from app.config import get_settings
from team.orchestrator import TeamCase


class PreflightError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


def check_static(case: TeamCase, action: str, params: dict[str, Any]) -> tuple[str, str]:
    """只用登记的资产和处置步骤核对目标，不信模型提供的类型/主机。"""
    if action not in {"restart_container", "start_container", "stop_container"}:
        raise PreflightError("action_unsupported", "当前只允许登记的容器写动作")
    container = str(params.get("container") or "")
    try:
        registry = Registry.load(get_settings().assets_path)
    except AssetError as exc:
        raise PreflightError("precondition_failed", "资产目录不可用或配置不合法") from exc
    services = [s for s in registry.services if s.runtime_id == container or s.name == container]
    if not services:
        raise PreflightError("target_not_found", "目标未登记在资产目录，不得审批执行")
    if len(services) != 1:
        raise PreflightError("precondition_failed", "目标对应多个服务，不能确定执行对象")
    service = services[0]
    if service.runtime_type == "unknown":
        raise PreflightError("runtime_unknown", "服务的运行时类型未确认")
    if service.runtime_type != "docker" or service.runtime_id != container:
        raise PreflightError("runtime_mismatch", "动作与登记的运行时及目标名称不一致")
    if not registry.get_asset(service.asset_id):
        raise PreflightError("precondition_failed", "目标资产不存在")
    return service.asset_id, service.runtime_id


def target_exists(host: str, container: str) -> bool:
    """在已配置执行主机上检查容器是否存在；超时或查询失败一律拒绝。"""
    try:
        result = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host,
             f"docker inspect --type container {container}"],
            capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def check_dynamic(case: TeamCase, action: str, params: dict[str, Any]) -> None:
    import os

    asset_id, container = check_static(case, action, params)
    try:
        asset = Registry.load(get_settings().assets_path).get_asset(asset_id)
    except AssetError as exc:
        raise PreflightError("precondition_failed", "资产目录不可用或配置不合法") from exc
    host = os.environ.get("AIOPS_SSH_HOST", "").strip()
    if not host:
        raise PreflightError("precondition_failed", "未配置执行主机，无法查询目标")
    if host not in {asset.mgmt_ip, asset.hostname}:
        raise PreflightError("runtime_mismatch", "执行主机与登记资产不一致")
    if not target_exists(host, container):
        raise PreflightError("target_not_found", "执行主机上未找到登记容器或查询失败")
