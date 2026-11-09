# -*- coding: utf-8 -*-
"""W2 · 事件队列 HTTP 接口。

用途：值班台看队列、失败重试、手动触发一次扫描（自动开案开关关闭时也能演示）。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app import alerts, policy
from app.auth import require_access
from app.config import get_settings
from app.events import EventStore

router = APIRouter(prefix="/api/events", tags=["events"], dependencies=[Depends(require_access)])


def get_event_store() -> EventStore:
    return EventStore(get_settings().event_db_path)


@router.get("")
def list_events(
    limit: int = Query(20, ge=1, le=200),
    status: str = Query("", max_length=20),
    store: EventStore = Depends(get_event_store),
) -> dict[str, Any]:
    return {"stats": store.stats(), "count": len(items := store.recent(limit, status)), "items": items}


@router.get("/stats")
def event_stats(store: EventStore = Depends(get_event_store)) -> dict[str, Any]:
    return {"stats": store.stats(), "enabled": get_settings().aiops_autodiagnose == "on"}


@router.get("/worker")
def worker_status(request: Request) -> dict[str, Any]:
    worker = getattr(request.app.state, "worker", None)
    return worker.status() if worker else {"running": False, "reason": "未启用（AIOPS_AUTODIAGNOSE=off）"}


@router.post("/{event_id}/retry")
def retry_event(event_id: str, store: EventStore = Depends(get_event_store)) -> dict[str, Any]:
    if not store.retry(event_id):
        raise HTTPException(status_code=409, detail="该事件当前状态不可重试")
    return {"retried": True, "event": store.get(event_id)}


class ScanRequest(BaseModel):
    limit: int = Field(default=200, ge=1, le=500)
    dry_run: bool = Field(default=False, description="只评估不落库")


@router.post("/scan")
def scan_alerts(req: ScanRequest, store: EventStore = Depends(get_event_store)) -> dict[str, Any]:
    """扫一遍当前告警，按策略入队（手动兜底入口）。"""
    settings = get_settings()
    queued, skipped = [], []
    seen: set[str] = set()
    for a in alerts.recent(req.limit):
        if a.get("state") != "open":
            continue
        fp = a.get("fingerprint") or ""
        if not fp or fp in seen:
            continue
        seen.add(fp)
        d = policy.decide(a, min_severity=settings.autodiagnose_min_severity,
                          min_age_s=settings.autodiagnose_min_age_s)
        if d["action"] == "enqueue":
            if not req.dry_run:
                ev, created = store.enqueue(a, priority=d["priority"],
                                            max_attempts=settings.event_max_attempts)
                queued.append({"fingerprint": fp, "event_id": ev["id"], "created": created})
            else:
                queued.append({"fingerprint": fp, "dry_run": True})
        else:
            skipped.append({"fingerprint": fp, "reason": d["reason"]})
    return {"queued": queued, "skipped": skipped, "dry_run": req.dry_run}
