# -*- coding: utf-8 -*-
"""W6 · 有效配置回显（演示前现场核对，不返回任何密钥）。"""

from __future__ import annotations

import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth import require_access
from app.config import get_settings
from app.llm_runtime import get_runtime
from app.switches import effective_switches, set_autodiagnose_switch, set_execution_switch
from llm.base import LLMNotConfigured
from llm.errors import classify_llm_error

router = APIRouter(prefix="/api/system", tags=["system"], dependencies=[Depends(require_access)])


class ProfileRequest(BaseModel):
    profile_id: str = Field(min_length=1, max_length=64)


class ProbeRequest(ProfileRequest):
    require_tools: bool = True


class SwitchRequest(ProfileRequest):
    probe: bool = True
    require_tools: bool = True


class ExecutionSwitchBody(BaseModel):
    enabled: bool
    actor: str = Field(default="workbench", min_length=1, max_length=64)


class AutodiagnoseSwitchBody(BaseModel):
    enabled: bool
    actor: str = Field(default="workbench", min_length=1, max_length=64)


@router.post("/switches/autodiagnose")
def set_autodiagnose(body: AutodiagnoseSwitchBody) -> dict[str, Any]:
    """开关「自动诊断」：只读，运行时生效；开启前必须有可用模型 Key。"""
    if body.enabled and not get_runtime().key_configured():
        raise HTTPException(
            status_code=409,
            detail="未配置模型 Key：开启后告警只会排队，无法完成诊断",
        )
    state = set_autodiagnose_switch(body.enabled, actor=body.actor)
    return {"switches": state, "changed_by": body.actor, "enabled": body.enabled}


@router.post("/switches/execution")
def set_execution(body: ExecutionSwitchBody) -> dict[str, Any]:
    """开启/关闭「自动修复」：运行时生效，不改 .env、不重启服务。"""
    state = set_execution_switch(body.enabled, actor=body.actor)
    return {"switches": state, "changed_by": body.actor, "enabled": body.enabled}


@router.get("/switches")
def switches(request: Request) -> dict[str, Any]:
    s = get_settings()
    worker = getattr(request.app.state, "worker", None)
    worker_status = worker.status() if worker else {"running": False, "cost_today_usd": 0.0}
    today = float(worker_status.get("cost_today_usd", 0.0) or 0.0)
    day_budget = float(s.budget_usd_per_day)
    ratio = today / day_budget if day_budget > 0 else 0.0
    if ratio >= 1.0:
        level = "exhausted"
    elif ratio >= 0.95:
        level = "critical"
    elif ratio >= 0.80:
        level = "warning"
    else:
        level = "ok"
    return {
        "switches": effective_switches().to_dict(),
        "worker": worker_status,
        "budget": {
            "per_run_usd": s.budget_usd_per_run,
            "per_day_usd": s.budget_usd_per_day,
            "today_cost_usd": round(today, 6),
            "remaining_usd": round(max(0.0, day_budget - today), 6),
            "usage_ratio": round(ratio, 4),
            "warning_level": level,
        },
        "targets": {"prometheus": s.prometheus_url, "loki": s.loki_url},
        "execution": {"ssh_host": os.environ.get("AIOPS_SSH_HOST", "").strip()},
        "event_db": s.event_db_path,
        "assets": s.assets_path,
    }


@router.get("/llm")
def llm_status() -> dict[str, Any]:
    """当前模型、预算、今日 token/费用；不返回任何 Key。"""
    return get_runtime().status()


@router.get("/llm/profiles")
def llm_profiles() -> dict[str, Any]:
    return {
        "current": get_runtime().current_profile().id,
        "profiles": get_runtime().public_profiles(),
    }


@router.get("/llm/catalog")
async def llm_catalog(refresh: bool = False) -> dict[str, Any]:
    """动态发现已配置 provider 的模型；refresh=true 绕过 5 分钟缓存。"""
    return await get_runtime().catalog(force=refresh)


@router.post("/llm/probe")
async def llm_probe(req: ProbeRequest) -> dict[str, Any]:
    runtime = get_runtime()
    try:
        return await runtime.probe(req.profile_id, require_tools=req.require_tools)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/llm/switch")
async def llm_switch(req: SwitchRequest) -> dict[str, Any]:
    runtime = get_runtime()
    probe_result: dict[str, Any] | None = None

    # 有任务在跑时不切换，避免同一张工单混用两个模型。
    try:
        from app.api.team_routes import has_active_job

        if has_active_job():
            raise HTTPException(status_code=409, detail="已有三岗任务运行中，完成后才能切换模型")
    except ImportError:
        pass

    if req.probe:
        probe_result = await runtime.probe(req.profile_id, require_tools=req.require_tools)
        if not probe_result.get("ok"):
            error = probe_result.get("error") or {
                "code": "probe_failed",
                "title": "切换前探测未通过",
                "message": "新模型没有通过 JSON/工具调用探测，未切换",
                "action": "请检查 Key、额度或模型能力",
            }
            raise HTTPException(
                status_code=409,
                detail={"error": error, "probe": probe_result},
            )

    try:
        status = runtime.switch(req.profile_id)
    except LLMNotConfigured as exc:
        raise HTTPException(status_code=400, detail=classify_llm_error(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    # 单 Agent 仍是进程内实例；三岗执行器每次请求自建，天然使用新 profile。
    from app.api.routes import reset_agent

    reset_agent()
    return {"status": status, "probe": probe_result}
