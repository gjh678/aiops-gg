# -*- coding: utf-8 -*-
"""告警接入 API：Alertmanager webhook、站内告警列表、飞书测试。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.alerts import format_alert_text, normalize, push_feishu, recent, save
from app.auth import require_access
from app.logging import get_logger

router = APIRouter(
    prefix="/api/alerts", tags=["alerts"], dependencies=[Depends(require_access)],
)
logger = get_logger(__name__)


class TestRequest(BaseModel):
    text: str = Field(default="AIOps 告警通道测试", max_length=500)


@router.post("/webhook")
async def post_webhook(payload: dict[str, Any]) -> dict:
    """接收 Alertmanager 的 webhook（Alertmanager 侧用 ?token= 或 X-Access-Token）。"""
    if payload.get("data_class") == "synthetic_fixture":
        raise HTTPException(status_code=422, detail="演示数据不得写入正式告警流")
    items = normalize(payload)
    if not items:
        return {"accepted": 0, "pushed": False, "reason": "payload 中没有 alerts"}
    save(items)
    first = items[0]
    pushed = False
    for it in items:
        r = push_feishu(format_alert_text(it))
        pushed = pushed or bool(r.get("ok"))
    logger.info("alerts ingested", extra={"run_id": first["id"], "span": f"count={len(items)}"})
    return {
        "accepted": len(items), "pushed": pushed,
        "ids": [i["id"] for i in items],
        "hint": "已落盘 ops/alerts/alerts.jsonl；点 /console 或 /team 发起诊断",
    }


@router.get("/recent")
async def get_recent(limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"count": len(items := recent(limit)), "items": items}


@router.post("/test")
async def post_test(req: TestRequest) -> dict:
    return push_feishu(req.text)
