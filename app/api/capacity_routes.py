# -*- coding: utf-8 -*-
"""P1 容量预测 API：只读，不执行清理或扩容动作。"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import require_access
from app.capacity import CapacityError, forecast_disks

router = APIRouter(
    prefix="/api/capacity",
    tags=["capacity"],
    dependencies=[Depends(require_access)],
)


@router.get("/disks")
async def disk_forecasts(
    horizon_days: int = Query(7, ge=1, le=90),
) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(forecast_disks, horizon_days=horizon_days)
    except CapacityError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
