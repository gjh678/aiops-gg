# -*- coding: utf-8 -*-
"""处置动作 API：目录、执行（审批后）、审计。

与 `tools/`（agent 只读工具）分开：这里是**人**触发的写操作，
必须带 approved_by，且默认演练模式，不做静默执行。
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.actions import ActionError, build_command, catalog, execute, recent
from app import action_ledger
from starlette.concurrency import run_in_threadpool
from app.api.team_routes import get_store, _fetch, _remember
from team import TeamStatus
from app.auth import require_access
from app.logging import get_logger

router = APIRouter(
    prefix="/api/actions", tags=["actions"], dependencies=[Depends(require_access)],
)
logger = get_logger(__name__)


class ExecuteRequest(BaseModel):
    action: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    case_id: str = Field(default="", max_length=64)
    approved_by: str = Field(default="", max_length=64)
    note: str = Field(default="", max_length=500)


@router.get("/catalog")
async def get_catalog() -> dict:
    return {"actions": catalog()}


@router.post("/execute")
async def post_execute(req: ExecuteRequest) -> dict:
    async with _execution_lock:
        return await _execute_request(req)


_execution_lock = asyncio.Lock()


async def _execute_request(req: ExecuteRequest) -> dict:
    try:
        command, risk = build_command(req.action, req.params)
        if risk != "readonly" and not req.approved_by.strip():
            raise ActionError("请填写实际审批人")
        store = get_store()
        case = _fetch(req.case_id, store) if req.case_id else None
        if case is not None:
            if case.status not in {TeamStatus.AWAITING_APPROVAL, TeamStatus.VERIFYING, TeamStatus.FAILED}:
                raise ActionError("工单当前状态不可执行")
            commands = [str(step.get("command", "")).strip() for step in case.remediation.get("steps", [])]
            if command not in commands:
                raise ActionError("动作与工单处置方案不一致")
            if any(not r.get("dry_run") and r.get("exit_code") == 0 and r.get("command") == command for r in case.remediation.get("execution_records", [])):
                raise ActionError("该步骤已经成功执行，请勿重复提交")
        previous_status = case.status if case else None
        if case is not None:
            case.status = TeamStatus.EXECUTING
            store.save(case)
        record = await run_in_threadpool(execute,
            req.action, req.params,
            case_id=req.case_id, approved_by=req.approved_by, note=req.note,
        )
    except ActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if case is not None:
        case.remediation.setdefault("execution_records", []).append(record)
        case.status = previous_status if record["dry_run"] else (TeamStatus.VERIFYING if record["exit_code"] == 0 else TeamStatus.FAILED)
        from datetime import datetime, timezone
        case.updated_at = datetime.now(timezone.utc).isoformat()
        _remember(case)
        store.save(case)
    logger.info(
        "action executed",
        extra={"run_id": record["id"], "span": f"{req.action}:{record['exit_code']}"},
    )
    return record


@router.get("/audit")
async def get_audit(limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"count": len(items := recent(limit)), "items": items}


@router.get("/ledger")
async def get_ledger(
    limit: int = Query(50, ge=1, le=500),
    case_id: str = Query(default="", max_length=64),
) -> dict:
    items = action_ledger.list_actions(limit=limit, case_id=case_id)
    return {"count": len(items), "items": items}


@router.get("/ledger/{action_id}")
async def get_ledger_action(action_id: str) -> dict:
    item = action_ledger.latest(action_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"动作账本记录不存在：{action_id}")
    return item
