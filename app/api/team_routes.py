"""三岗协同的 HTTP 入口。

与 `/diagnose`（单 Agent）并列，便于做"单岗 vs 三岗"对照：
同一个输入框、同一条告警，分别打两个接口。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth import require_access
from app.config import get_settings
from app.logging import get_logger
from llm.registry import build_client
from team import Orchestrator, ReactRoleRunner, TeamCase, TeamStatus
from team.store import TicketStore
from tools import build_default_registry

router = APIRouter(
    prefix="/api/team", tags=["team"], dependencies=[Depends(require_access)],
)
logger = get_logger(__name__)

_orchestrator: Orchestrator | None = None
_cases: dict[str, TeamCase] = {}
_MAX_CACHED_CASES = 50


class TeamRunRequest(BaseModel):
    query: str = Field(min_length=1, max_length=4000, description="告警或现象描述")


class ApproveRequest(BaseModel):
    approved_by: str = Field(min_length=1, max_length=64, description="审批人")
    verification: dict[str, Any] = Field(
        default_factory=dict, description="SLO/业务验证结果，空对象会被拒绝",
    )
    note: str = Field(default="", max_length=2000)


def get_orchestrator() -> Orchestrator:
    """进程内单例；测试通过 dependency_overrides 注入假执行器。"""
    global _orchestrator
    if _orchestrator is None:
        settings = get_settings()
        if not settings.llm_api_key:
            raise HTTPException(
                status_code=503,
                detail="未配置 LLM_API_KEY：三岗各要调用一次模型，无法运行",
            )
        _orchestrator = Orchestrator(
            ReactRoleRunner.build(build_client(settings), build_default_registry())
        )
    return _orchestrator


def get_store() -> TicketStore:
    return TicketStore(get_settings().tickets_dir)


def _remember(case: TeamCase) -> None:
    _cases[case.case_id] = case
    while len(_cases) > _MAX_CACHED_CASES:
        _cases.pop(next(iter(_cases)))


def _fetch(case_id: str, store: TicketStore) -> TeamCase:
    case = _cases.get(case_id) or store.load(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"工单不存在：{case_id}")
    return case


def _payload(case: TeamCase, store: TicketStore) -> dict:
    return {**case.to_dict(), "ticket_dir": str(store.case_dir(case.case_id))}


@router.post("/run")
async def run_team(
    req: TeamRunRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
    store: TicketStore = Depends(get_store),
) -> dict:
    """跑完整三岗（调度 → 诊断 → 处置），停在待人工审批，绝不自行动手。"""
    case = await orchestrator.start(req.query)
    _remember(case)
    directory = store.save(case)
    logger.info(
        "team run finished",
        extra={
            "run_id": case.case_id,
            "span": case.status.value,
            "stop_reason": case.stop_reason,
            "cases": len(case.role_runs),
        },
    )
    if case.status is TeamStatus.ABORTED:
        logger.warning("team run aborted: %s", case.stop_reason)
    return {**_payload(case, store), "ticket_dir": str(directory)}


@router.post("/{case_id}/approve")
async def approve_case(
    case_id: str,
    req: ApproveRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
    store: TicketStore = Depends(get_store),
) -> dict:
    """人工审批通过后跑复盘岗并关单；未审批的工单一律拒绝。"""
    case = _fetch(case_id, store)
    if case.status is not TeamStatus.AWAITING_APPROVAL:
        raise HTTPException(
            status_code=409,
            detail=f"当前状态不可审批：{case.status.value}",
        )
    if not req.verification:
        raise HTTPException(status_code=422, detail="verification 不能为空：没有验证结果的关单不算关单")

    case = await orchestrator.approve(
        case,
        approved_by=req.approved_by,
        verification=req.verification,
        note=req.note,
    )
    _remember(case)
    store.save(case)
    logger.info("team case approved", extra={"run_id": case.case_id, "span": case.status.value})
    return _payload(case, store)


@router.get("/cases")
async def list_cases(
    limit: int = Query(20, ge=1, le=100),
    store: TicketStore = Depends(get_store),
) -> dict:
    return {"count": len(items := store.list_recent(limit)), "cases": items}


@router.get("/{case_id}")
async def get_case(case_id: str, store: TicketStore = Depends(get_store)) -> dict:
    return _payload(_fetch(case_id, store), store)
