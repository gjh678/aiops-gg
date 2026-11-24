# -*- coding: utf-8 -*-
"""恢复验证 API：列出探针、手动跑一次检查。

用途：
- 演练时不用等工单，直接 `POST /api/recovery/check` 看某个告警到底恢复没有；
- 前端/脚本可以查“哪些告警有症状探针”，避免回退到告警状态。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.auth import require_access
from app.config import get_settings
from app.recovery import RecoveryChecker, probe_catalog
from tools.prometheus import PrometheusClient

router = APIRouter(
    prefix="/api/recovery", tags=["recovery"], dependencies=[Depends(require_access)],
)


class CheckRequest(BaseModel):
    alertname: str = Field(min_length=1, max_length=128)
    instance: str = Field(min_length=1, max_length=256)
    max_wait_s: float = Field(default=120.0, gt=0, le=1800)
    interval_s: float = Field(default=10.0, gt=0, le=300)


@router.get("/probes")
async def list_probes() -> dict[str, Any]:
    probes = probe_catalog()
    return {"count": len(probes), "probes": probes}


@router.post("/check")
async def check(req: CheckRequest) -> dict[str, Any]:
    settings = get_settings()
    checker = RecoveryChecker(
        PrometheusClient(),
        interval_s=req.interval_s or settings.recovery_interval_s,
        max_wait_s=settings.recovery_max_wait_s,
    )
    result = await checker.wait_recovered(
        req.alertname, instance=req.instance,
        max_wait_s=req.max_wait_s, interval_s=req.interval_s,
    )
    return result.to_dict()
