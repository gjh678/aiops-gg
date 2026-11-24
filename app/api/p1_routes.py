# -*- coding: utf-8 -*-
"""P1 只读能力 API：服务 SLO、工单草稿、Docker 日志摘要。

三个接口都不执行修复，也不自动关单。
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_access
from app.log_analysis import analyze_docker_logs
from app.slo import SLOTarget, evaluate_targets
from app.ticket_draft import build_ticket_draft

router = APIRouter(prefix="/api/p1", tags=["p1"], dependencies=[Depends(require_access)])


class SLOCheckBody(BaseModel):
    service_id: str = Field(min_length=1, max_length=80)
    url: str = Field(min_length=8, max_length=500)
    expected_status: int = Field(default=200, ge=100, le=599)
    max_latency_ms: int = Field(default=800, ge=1, le=60000)
    attempts: int = Field(default=3, ge=1, le=10)


class SLORequest(BaseModel):
    targets: list[SLOCheckBody] = Field(min_length=1, max_length=20)
    timeout_s: float = Field(default=2.0, gt=0, le=10.0)


@router.post("/slo/check")
async def check_slo(req: SLORequest) -> dict[str, Any]:
    targets = [
        SLOTarget(
            service_id=x.service_id,
            url=x.url,
            expected_status=x.expected_status,
            max_latency_ms=x.max_latency_ms,
            attempts=x.attempts,
        )
        for x in req.targets
    ]
    try:
        return await asyncio.to_thread(evaluate_targets, targets, timeout_s=req.timeout_s)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class DraftRequest(BaseModel):
    alert: dict[str, Any]
    diagnosis: dict[str, Any] = Field(default_factory=dict)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    remediation: dict[str, Any] = Field(default_factory=dict)
    execution_source: str = Field(default="unknown", pattern="^(platform|external_manual|unknown)$")


@router.post("/ticket-draft")
async def create_ticket_draft(req: DraftRequest) -> dict[str, Any]:
    return await asyncio.to_thread(
        build_ticket_draft,
        alert=req.alert,
        diagnosis=req.diagnosis,
        evidence=req.evidence,
        remediation=req.remediation,
        execution_source=req.execution_source,
    )


class LogRequest(BaseModel):
    container: str = Field(min_length=1, max_length=63)
    tail: int = Field(default=200, ge=1, le=500)
    since: str = Field(default="15m", max_length=16)


@router.post("/logs/analyze")
async def analyze_logs(req: LogRequest) -> dict[str, Any]:
    result = await asyncio.to_thread(
        analyze_docker_logs, req.container, tail=req.tail, since=req.since
    )
    if result["status"] == "missing" and result.get("error"):
        # 运行环境没有 Docker 时返回 200 + missing，不把“未观测”伪装成日志异常。
        return result
    return result
