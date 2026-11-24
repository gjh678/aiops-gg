# -*- coding: utf-8 -*-
"""P0 巡检 API：手动运行、查看当前日报和执行尝试。"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth import require_access
from app.config import get_settings
from app.inspection import InspectionStore, run_inspection

router = APIRouter(
    prefix="/api/inspection",
    tags=["inspection"],
    dependencies=[Depends(require_access)],
)


class RunRequest(BaseModel):
    window_date: str | None = Field(default=None, max_length=40)
    include_capacity: bool | None = None


def _validate_window(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="window_date 必须是 YYYY-MM-DD") from exc
    return value


@router.post("/run")
async def run(req: RunRequest | None = None) -> dict[str, Any]:
    settings = get_settings()
    window = _validate_window(req.window_date if req else None)
    include_capacity = (
        settings.inspection_include_capacity
        if req is None or req.include_capacity is None
        else req.include_capacity
    )
    try:
        return await asyncio.to_thread(
            run_inspection,
            scope_path=settings.inspection_scope_path,
            db_path=settings.inspection_db_path,
            report_dir=settings.inspection_report_dir,
            window_date=window,
            task_type=settings.inspection_task_type,
            timeout_s=settings.inspection_timeout_s,
            include_capacity=include_capacity,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"巡检执行失败: {type(exc).__name__}: {exc}") from exc


@router.get("/reports")
async def list_reports(
    scope: str = "",
    limit: int = Query(30, ge=1, le=200),
) -> dict[str, Any]:
    settings = get_settings()
    store = InspectionStore(settings.inspection_db_path)
    items = store.list_reports(scope=scope, limit=limit)
    return {"count": len(items), "items": items}


@router.get("/reports/{report_id}")
async def get_report(report_id: str) -> dict[str, Any]:
    settings = get_settings()
    item = InspectionStore(settings.inspection_db_path).get_report(report_id)
    if item is None:
        raise HTTPException(status_code=404, detail="日报不存在")
    return item


@router.get("/attempts")
async def list_attempts(
    scope: str = "",
    window_date: str = "",
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    settings = get_settings()
    items = InspectionStore(settings.inspection_db_path).attempts(
        scope=scope, window_date=window_date, limit=limit
    )
    return {"count": len(items), "items": items}
