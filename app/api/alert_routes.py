# -*- coding: utf-8 -*-
"""告警接入 API：Alertmanager webhook、站内告警列表、飞书测试。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.alerts import (
    ack,
    format_alert_text,
    normalize,
    push_feishu,
    push_wecom,
    recent,
    resolve_by_fingerprint,
    save,
    silence,
    stats,
    unsilence,
    upsert,
)
from app import policy
from app.auth import require_access
from app.config import get_settings
from app.events import EventStore
from app.logging import get_logger
from app.switches import effective_switches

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
    # 去重：同一条告警被 Alertmanager 周期性重发时只更新，不新增
    dedupe = upsert(items)
    # Alertmanager 发 resolved：按 fingerprint 回收之前的 firing 记录
    for it in items:
        if it.get("status") == "resolved" and it.get("fingerprint"):
            resolve_by_fingerprint(it["fingerprint"], "Alertmanager 已恢复")
    # W2：合规告警入持久化队列（开关关闭时只落库，不烧模型）
    auto = {"enabled": False, "queued": 0, "skipped": []}
    settings = get_settings()
    if effective_switches().autodiagnose:
        auto["enabled"] = True
        store = EventStore(settings.event_db_path)
        stored = {a.get("fingerprint"): a.get("id", "") for a in recent(200)}
        for it in items:
            fp = it.get("fingerprint") or ""
            if it.get("status") == "resolved":
                store.close_by_fingerprint(fp, "Alertmanager 已恢复")
                continue
            d = policy.decide(it, min_severity=settings.autodiagnose_min_severity,
                              min_age_s=settings.autodiagnose_min_age_s)
            if d["action"] == "enqueue":
                it["id"] = stored.get(fp, it.get("id", ""))
                _ev, created = store.enqueue(it, priority=d["priority"],
                                             max_attempts=settings.event_max_attempts)
                auto["queued"] += 1 if created else 0
            else:
                auto["skipped"].append(policy.explain(it, d))

    first = items[0]
    pushed = False
    pushed_wecom = False
    for it in items:
        r = push_feishu(format_alert_text(it))
        pushed = pushed or bool(r.get("ok"))
        rw = push_wecom(format_alert_text(it))
        pushed_wecom = pushed_wecom or bool(rw.get("ok"))
    logger.info("alerts ingested", extra={"run_id": first["id"], "span": f"count={len(items)}"})
    return {
        "accepted": len(items), "pushed": pushed, "pushed_wecom": pushed_wecom, "dedupe": dedupe,
        "ids": [i["id"] for i in items],
        "auto": auto,
        "hint": "已落盘 ops/alerts/alerts.jsonl；点 /console 或 /team 发起诊断",
    }


@router.get("/recent")
async def get_recent(limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"count": len(items := recent(limit)), "items": items}


class AckRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="", max_length=200)


class SilenceRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="", max_length=200)
    duration_minutes: int = Field(default=60, ge=1, le=1440)


@router.post("/{alert_id}/ack")
async def post_ack(alert_id: str, req: AckRequest) -> dict:
    """人工忽略一条告警（没有工单时的唯一出路），留操作人和理由。"""
    hit = ack(alert_id, req.actor, req.reason)
    if not hit:
        raise HTTPException(status_code=404, detail=f"告警不存在：{alert_id}")
    return {"ok": True, "alert_id": alert_id, "state": "ignored", "stats": stats()}


@router.post("/{alert_id}/silence")
async def post_silence(alert_id: str, req: SilenceRequest) -> dict:
    """临时静默告警，保留记录；到期后自动恢复可见。"""
    hit = silence(alert_id, req.actor, req.reason, req.duration_minutes)
    if not hit:
        raise HTTPException(status_code=404, detail=f"告警不存在或已结束：{alert_id}")
    return {"ok": True, "alert_id": alert_id, "silenced": True, "duration_minutes": req.duration_minutes}


@router.delete("/{alert_id}/silence")
async def delete_silence(alert_id: str) -> dict:
    hit = unsilence(alert_id)
    if not hit:
        raise HTTPException(status_code=404, detail=f"告警不存在：{alert_id}")
    return {"ok": True, "alert_id": alert_id, "silenced": False}


@router.get("/summary")
async def get_summary() -> dict:
    """未处理 / 处理中 / 已处置 三个口径，前端红点只数未处理。"""
    return stats()


@router.post("/test")
async def post_test(req: TestRequest) -> dict:
    return push_feishu(req.text)


@router.post("/test/wecom")
async def post_test_wecom(req: TestRequest) -> dict:
    return push_wecom(req.text)
