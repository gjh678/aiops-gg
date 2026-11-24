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
from starlette.concurrency import run_in_threadpool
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
    """Legacy action endpoint is read-only; workflow writes live under /api/team.

    The access token is shared and request-supplied actor fields are not an
    authenticated identity, so this compatibility route must never mutate a
    case or execute a write action.
    """
    async with _execution_lock:
        return await _execute_request(req)


_execution_lock = asyncio.Lock()


async def _execute_request(req: ExecuteRequest) -> dict:
    try:
        _command, risk = build_command(req.action, req.params)
        if risk != "readonly":
            raise ActionError("旧动作入口仅允许只读核查；写操作请使用工作台受控流程")
        record = await run_in_threadpool(
            execute, req.action, req.params,
            case_id="", approved_by="", note=req.note,
        )
    except ActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    logger.info(
        "readonly action executed",
        extra={"run_id": record["id"], "span": f"{req.action}:{record['exit_code']}"},
    )
    return record


@router.get("/audit")
async def get_audit(limit: int = Query(50, ge=1, le=200)) -> dict:
    return {"count": len(items := recent(limit)), "items": items}
