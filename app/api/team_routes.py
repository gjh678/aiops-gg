"""三岗协同的 HTTP 入口。

与 `/diagnose`（单 Agent）并列，便于做"单岗 vs 三岗"对照：
同一个输入框、同一条告警，分别打两个接口。
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app import workflow
from app.team_jobs import jobs
from team.orchestrator import new_case_id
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
    alert_id: str = Field(default="", max_length=128)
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
            ReactRoleRunner.build(build_client(settings), build_default_registry(), event_sink=jobs.emit),
            event_sink=jobs.emit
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


_tasks: set[asyncio.Task] = set()


async def _run_job(case_id, req, orchestrator, store):
    try:
        case = await orchestrator.start(req.query, case_id=case_id, alert_id=req.alert_id)
        store.save(case)
        _remember(case)
        jobs.finish(case_id, _payload(case, store))
    except Exception:
        logger.exception("team job failed")
        jobs.fail(case_id, "诊断任务失败，请查看服务日志")


@router.post("/jobs", status_code=202)
async def start_job(
    req: TeamRunRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
    store: TicketStore = Depends(get_store),
) -> dict:
    if any(not task.done() for task in _tasks):
        raise HTTPException(status_code=409, detail="已有诊断任务运行中，请等待完成")
    case_id = new_case_id()
    snapshot = jobs.create(case_id, req.query, alert_id=req.alert_id)
    task = asyncio.create_task(_run_job(case_id, req, orchestrator, store))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return snapshot


@router.get("/jobs/{case_id}")
async def get_job(case_id: str, store: TicketStore = Depends(get_store)) -> dict:
    snapshot = jobs.snapshot(case_id)
    if snapshot is not None:
        return snapshot
    case = store.load(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="任务不存在或服务已重启")
    return {"case_id": case_id, "state": "completed", "events": [],
            "result": _payload(case, store)}


@router.post("/run")
async def run_team(
    req: TeamRunRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
    store: TicketStore = Depends(get_store),
) -> dict:
    """跑完整三岗（调度 → 诊断 → 处置），停在待人工审批，绝不自行动手。"""
    case = await orchestrator.start(req.query, alert_id=req.alert_id)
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
    """兼容老页面的「一站式」审批：批准 + 验证 + 关单。

    新页面走 /approval → /execution → /verification 三步，三步都会留迁移审计；
    这里同样补记 approved / verifying 两条，避免同一个工单出现两套记录。
    """
    case = _fetch(case_id, store)
    if case.status not in {TeamStatus.AWAITING_APPROVAL, TeamStatus.VERIFYING}:
        raise HTTPException(
            status_code=409,
            detail=f"当前状态不可审批：{case.status.value}",
        )
    if not req.verification:
        raise HTTPException(status_code=422, detail="verification 不能为空：没有验证结果的关单不算关单")

    if case.status is TeamStatus.AWAITING_APPROVAL:
        workflow.record(case, TeamStatus.APPROVED, actor=req.approved_by,
                        action="approve", detail=req.note or "一站式审批：批准")
    if case.status is TeamStatus.APPROVED:
        workflow.record(case, TeamStatus.VERIFYING, actor=req.approved_by,
                        action="verify", detail="一站式审批：带验证依据进入验证", verification=req.verification)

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


class CloseRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=200, description="关单理由，如：诊断为误报，无需处置")


@router.post("/{case_id}/close")
async def close_case(
    case_id: str,
    req: CloseRequest,
    store: TicketStore = Depends(get_store),
) -> dict:
    """「无需处置」关单。

    处置岗判定误报时 steps 为空、requires_approval 为 false，
    走不了执行流程；但工单必须有出路，否则永远卡在 approved，
    告警也永远不恢复。这里只允许「已批准 + 无处置步骤」的工单走这条路。
    """
    case = _fetch(case_id, store)
    if case.status is not TeamStatus.APPROVED:
        raise HTTPException(
            status_code=409,
            detail=f"只有已批准的工单可以按「无需处置」关单，当前状态：{case.status.value}",
        )
    steps = ((case.remediation or {}).get("steps") or [])
    if steps:
        raise HTTPException(
            status_code=422,
            detail="该工单存在处置方案，请走「执行 → 验证」流程，不要直接关单",
        )

    workflow.record(case, TeamStatus.CLOSING, actor=req.actor,
                    action="close_without_action", detail=req.reason)
    workflow.record(case, TeamStatus.CLOSED, actor=req.actor,
                    action="closed", detail=req.reason,
                    verification={"result": req.reason, "basis": "处置岗判定无需处置"})
    _remember(case)
    store.save(case)
    logger.info("team case closed without action", extra={"run_id": case.case_id})
    return _payload(case, store)


class ApprovalRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    note: str = Field(default="", max_length=2000)


class ExecutionRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    action: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)
    note: str = Field(default="", max_length=500)


class VerificationRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    verification: dict[str, Any] = Field(default_factory=dict)
    passed: bool = True
    note: str = Field(default="", max_length=2000)


@router.post("/{case_id}/approval")
async def approve_step(case_id: str, req: ApprovalRequest, store: TicketStore = Depends(get_store)) -> dict:
    """第一步：待审批 → 已批准。只记审批，不执行、不关单。"""
    case = _fetch(case_id, store)
    if case.status is not TeamStatus.AWAITING_APPROVAL:
        raise HTTPException(status_code=409, detail=f"当前状态不可批准：{case.status.value}")
    case.approval = {
        "approved": True, "approved_by": req.actor,
        "at": workflow._now(), "note": req.note,
    }
    try:
        workflow.record(case, TeamStatus.APPROVED, actor=req.actor, action="approve", detail=req.note)
    except workflow.TransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _remember(case)
    store.save(case)
    return _payload(case, store)


@router.post("/{case_id}/execution")
async def execute_step(case_id: str, req: ExecutionRequest, store: TicketStore = Depends(get_store)) -> dict:
    """第二步：已批准 → 执行中 → 待验证 / 执行失败。

    命令返回成功只代表命令跑通，案子停在「待验证」，必须另外给验证依据才允许关单。
    """
    from app.actions import ActionError, build_command, execute

    case = _fetch(case_id, store)
    if case.status not in {TeamStatus.APPROVED, TeamStatus.FAILED}:
        raise HTTPException(status_code=409, detail=f"当前状态不可执行：{case.status.value}")
    try:
        command, risk = build_command(req.action, req.params)
    except ActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    steps = [str(s.get("command", "")).strip() for s in case.remediation.get("steps", [])]
    if steps and command not in steps:
        raise HTTPException(status_code=422, detail="动作与工单处置方案不一致，拒绝执行")

    try:
        workflow.record(case, TeamStatus.EXECUTING, actor=req.actor, action="execute",
                        detail=f"{req.action} · {command}")
    except workflow.TransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    record = await asyncio.to_thread(
        execute, req.action, req.params,
        case_id=case.case_id, approved_by=req.actor, note=req.note,
    )
    case.remediation.setdefault("execution_records", []).append(record)

    if record.get("dry_run"):
        # 演练模式没有真的动手：退回已批准，不能假装进入待验证
        workflow.append_entry(case, "executing", "approved", actor=req.actor, action="execute",
                              detail="演练模式：命令未真正执行", result=record)
        case.status = TeamStatus.APPROVED
    elif record.get("exit_code") == 0:
        workflow.record(case, TeamStatus.VERIFYING, actor=req.actor, action="execute",
                        detail="命令执行成功，等待人工验证故障是否恢复", result=record)
    else:
        workflow.record(case, TeamStatus.FAILED, actor=req.actor, action="execute",
                        detail="命令执行失败", result=record)

    _remember(case)
    store.save(case)
    return {**_payload(case, store), "execution": record}


@router.post("/{case_id}/verification")
async def verify_step(
    case_id: str,
    req: VerificationRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
    store: TicketStore = Depends(get_store),
) -> dict:
    """第三步：待验证 → 已完成 / 执行失败。验证不通过就停在失败，不许关单。"""
    case = _fetch(case_id, store)
    if case.status not in {TeamStatus.VERIFYING, TeamStatus.APPROVED}:
        raise HTTPException(status_code=409, detail=f"当前状态不可验证：{case.status.value}")
    if req.passed and not req.verification:
        raise HTTPException(status_code=422, detail="verification 不能为空：没有依据的关单不算关单")

    if not req.passed:
        workflow.record(case, TeamStatus.FAILED, actor=req.actor, action="verify",
                        detail=req.note or "验证未通过", verification=req.verification)
        _remember(case)
        store.save(case)
        return _payload(case, store)

    from_status = case.status.value
    case.verification = dict(req.verification)
    case = await orchestrator.approve(
        case, approved_by=req.actor, verification=req.verification, note=req.note,
    )
    # 编排器内部完成 closing → closed，这里补齐这两条审计
    workflow.append_entry(case, from_status, "closing", actor=req.actor, action="verify",
                          detail=req.note or "验证通过，进入复盘关单", verification=req.verification)
    if case.status is TeamStatus.CLOSED:
        workflow.append_entry(case, "closing", "closed", actor=req.actor, action="close",
                              detail="复盘岗已出报告，工单关闭")
    _remember(case)
    store.save(case)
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


class DecisionRequest(BaseModel):
    decision: str = Field(pattern="^(rejected|cancelled)$")
    actor: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=1000)


@router.post("/{case_id}/decision")
async def decide_case(case_id: str, req: DecisionRequest, store: TicketStore = Depends(get_store)) -> dict:
    case = _fetch(case_id, store)
    if case.status is not TeamStatus.AWAITING_APPROVAL:
        raise HTTPException(status_code=409, detail="仅待审批工单可以拒绝或取消")
    target = TeamStatus.REJECTED if req.decision == "rejected" else TeamStatus.CANCELLED
    try:
        entry = workflow.record(case, target, actor=req.actor, action=req.decision, detail=req.reason)
    except workflow.TransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    case.approval = {"approved": False, "decision": req.decision, "approved_by": req.actor,
                     "note": req.reason, "at": entry["at"]}
    store.save(case)
    _remember(case)
    return _payload(case, store)
