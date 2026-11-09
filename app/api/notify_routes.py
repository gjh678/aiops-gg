# -*- coding: utf-8 -*-
"""W5 · 通知测试与送达日志。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app import notify
from app.auth import require_access

router = APIRouter(prefix="/api/notify", tags=["notify"], dependencies=[Depends(require_access)])


class TestRequest(BaseModel):
    channel: str = Field(default="mock", pattern="^(mock|feishu|wecom)$")
    text: str = Field(default="AIOps 通知连通性测试", max_length=500)


@router.post("/test")
async def test_notify(req: TestRequest) -> dict[str, Any]:
    try:
        return await notify.send(req.channel, req.text)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/log")
def notify_log(limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
    return {"count": len(items := notify.recent(limit)), "items": items}
