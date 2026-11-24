"""三岗协同的 HTTP 入口。

与 `/diagnose`（单 Agent）并列，便于做"单岗 vs 三岗"对照：
同一个输入框、同一条告警，分别打两个接口。
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app import alerts, checks, evidence, workflow
from app.team_jobs import jobs
from team.orchestrator import new_case_id
from app.auth import require_access
from app.config import get_settings
from app.llm_runtime import get_runtime
from app.logging import get_logger
from team import Orchestrator, ReactRoleRunner, TeamCase, TeamStatus
from team.evidence_audit import false_positive_verdict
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
    source: str = Field(default="web", max_length=32, description="任务来源：web / wecom / api")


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
        runtime = get_runtime()
        if not runtime.key_configured():
            raise HTTPException(
                status_code=503,
                detail="未配置当前模型档位的 Key：三岗各要调用一次模型，无法运行",
            )
        _orchestrator = Orchestrator(
            ReactRoleRunner.build(runtime.build_client(), build_default_registry(), event_sink=jobs.emit),
            event_sink=jobs.emit
        )
    return _orchestrator


def reset_orchestrator() -> None:
    """模型切换后清掉旧 orchestrator，下一次三岗任务用新 profile。"""
    global _orchestrator
    _orchestrator = None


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


def has_active_job() -> bool:
    return any(not task.done() for task in _tasks)

# 同一工单的执行必须串行：并发请求会从磁盘 load 到「已批准」的旧快照，
# 导致同一条命令被执行两遍。per-case 锁把「检查 → 迁移 → 落盘」收成原子操作。
_execution_locks: dict[str, asyncio.Lock] = {}
_MAX_LOCKS = 256


def _execution_lock_for(case_id: str) -> asyncio.Lock:
    lock = _execution_locks.get(case_id)
    if lock is None:
        if len(_execution_locks) >= _MAX_LOCKS:
            for key in [k for k, v in _execution_locks.items() if not v.locked()][: _MAX_LOCKS // 2]:
                _execution_locks.pop(key, None)
        lock = asyncio.Lock()
        _execution_locks[case_id] = lock
    return lock


async def _auto_close_if_false_positive(case: TeamCase, orchestrator: Orchestrator) -> None:
    """高置信度误报自动关单的入口；判定结果写回 diagnosis，页面可直接展示。"""
    settings = get_settings()
    if not settings.auto_close_false_positive:
        return
    if case.status is not TeamStatus.AWAITING_APPROVAL:
        return

    verdict = false_positive_verdict(
        case.diagnosis, case.remediation, settings.auto_close_min_confidence,
    )
    if not verdict["eligible"]:
        case.diagnosis["auto_close"] = {**verdict, "closed": False, "at": workflow._now()}
        return

    closed = await orchestrator.auto_close_false_positive(
        case,
        min_confidence=settings.auto_close_min_confidence,
        actor="系统:高置信度误报",
    )
    case.diagnosis["auto_close"] = {**verdict, "closed": closed, "at": workflow._now()}
    if closed:
        alerts.resolve_for_case(case.case_id, "系统:高置信度误报", "高置信度误报自动关单")


async def _run_job(case_id, req, orchestrator, store):
    try:
        case = await orchestrator.start(req.query, case_id=case_id, alert_id=req.alert_id)
        if req.alert_id:
            alerts.link_case(req.alert_id, case.case_id)
        await _auto_close_if_false_positive(case, orchestrator)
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
    snapshot = jobs.create(case_id, req.query, alert_id=req.alert_id, source=req.source)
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


@router.get("/jobs")
async def list_jobs(
    limit: int = Query(20, ge=1, le=100),
    source: str = Query(default="", max_length=32),
) -> dict:
    """列出内存中的任务，控制台用它发现企业微信发起的实时任务。"""
    items = jobs.list_snapshots(limit=limit, source=source or None)
    return {"count": len(items), "jobs": items}


@router.post("/run")
async def run_team(
    req: TeamRunRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
    store: TicketStore = Depends(get_store),
) -> dict:
    """跑完整三岗（调度 → 诊断 → 处置），停在待人工审批，绝不自行动手。"""
    case = await orchestrator.start(req.query, alert_id=req.alert_id)
    if req.alert_id:
        alerts.link_case(req.alert_id, case.case_id)
    await _auto_close_if_false_positive(case, orchestrator)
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
    """Unsafe legacy approval/closure is retired; use the workbench workflow."""
    raise HTTPException(
        status_code=410,
        detail="旧一站式审批关单已停用；请在工作台使用审批、演练执行和服务端采证流程",
    )


class CloseRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    reason: str = Field(min_length=1, max_length=200, description="关单理由，如：诊断为误报，无需处置")


@router.post("/{case_id}/close")
async def close_case(
    case_id: str,
    req: CloseRequest,
    store: TicketStore = Depends(get_store),
) -> dict:
    """Legacy no-action closure is retired; disposition is not recovery proof."""
    raise HTTPException(
        status_code=410,
        detail="旧无需处置关单已停用；误报/无需处置与已恢复分开记录，不能替代恢复验收",
    )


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
    execution_source: str = Field(default="none", pattern="^(none|external_manual)$")
    passed: bool = True
    note: str = Field(default="", max_length=2000)
    # 先用症状探针自动验证，再关单。这一步不看 alert.status，直接查指标。
    auto_check: bool = Field(default=False, description="自动跑恢复探针")
    alertname: str = Field(default="", max_length=128, description="auto_check 时的告警名")


@router.post("/{case_id}/approval")
async def approve_step(case_id: str, req: ApprovalRequest, store: TicketStore = Depends(get_store)) -> dict:
    async with _execution_lock_for(case_id):
        return await _approve_step_locked(case_id, req, store)


async def _approve_step_locked(case_id: str, req: ApprovalRequest, store: TicketStore) -> dict:
    """第一步：待审批 → 已批准。只记审批，不执行、不关单。"""
    case = _fetch(case_id, store)
    if case.status is not TeamStatus.AWAITING_APPROVAL:
        raise HTTPException(status_code=409, detail=f"当前状态不可批准：{case.status.value}")
    picked = checks.pick_write_step((case.remediation or {}).get("steps") or [])
    if picked:
        from app.preflight import PreflightError, check_static
        action = {"restart": "restart_container", "start": "start_container", "stop": "stop_container"}[picked["verb"]]
        try:
            check_static(case, action, {"container": picked["container"]})
        except PreflightError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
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
    async with _execution_lock_for(case_id):
        return await _execute_locked(case_id, req, store)


async def _execute_locked(case_id: str, req: ExecutionRequest, store: TicketStore) -> dict:
    from app.actions import ActionError, build_command, execute

    case = _fetch(case_id, store)
    if case.status is not TeamStatus.APPROVED:
        raise HTTPException(status_code=409, detail=f"当前状态不可执行：{case.status.value}")
    check_executor_binding(case, req.actor)
    try:
        command, _ = build_command(req.action, req.params)
    except ActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    steps = [str(s.get("command", "")).strip() for s in (case.remediation or {}).get("steps", [])]
    if command not in steps:
        raise HTTPException(status_code=422, detail="动作与工单处置方案不一致，拒绝执行")
    from app.preflight import PreflightError, check_static
    try:
        check_static(case, req.action, req.params)
    except PreflightError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        workflow.record(case, TeamStatus.EXECUTING, actor=req.actor, action="execute",
                        detail=f"{req.action} · {command}")
    except workflow.TransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # 迁移后立即落盘：执行要花几秒，期间再来一个请求不能读到「已批准」的旧快照
    _remember(case)
    store.save(case)

    record = await asyncio.to_thread(
        execute, req.action, req.params,
        case_id=case.case_id, approved_by=req.actor, note=req.note,
        force_dry_run=True,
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
    async with _execution_lock_for(case_id):
        return await _verify_locked(case_id, req, orchestrator, store)


async def _verify_locked(
    case_id: str,
    req: VerificationRequest,
    orchestrator: Orchestrator,
    store: TicketStore,
) -> dict:
    """第三步：待验证 → 已完成 / 执行失败。验证不通过就停在失败，不许关单。"""
    case = _fetch(case_id, store)
    if case.status not in {TeamStatus.VERIFYING, TeamStatus.APPROVED}:
        raise HTTPException(status_code=409, detail=f"当前状态不可验证：{case.status.value}")
    if req.passed and not req.verification and not req.auto_check:
        raise HTTPException(status_code=422, detail="verification 不能为空：没有依据的关单不算关单")

    # 自动恢复验证只使用工单绑定的告警与目标；请求体中的名称不构成证据。
    if req.auto_check and req.passed:
        alert_name, instance = _alert_context(case)
        if not alert_name or not instance:
            raise HTTPException(status_code=422, detail="工单缺少绑定的告警或目标，不能自动判定恢复")
        result = await _recovery_verdict(alert_name, instance)
        if not (result.get("passed") is True and result.get("conclusive") is True):
            raise HTTPException(
                status_code=409,
                detail=f"自动恢复验证未通过：{'；'.join(result.get('reasons') or ['缺少可信目标证据'])}",
            )
        req.verification = {**(req.verification or {}), "auto_check": result}

    if req.passed and req.execution_source != "external_manual":
        if not _platform_execution(case):
            raise HTTPException(status_code=422, detail="未发现本工单真实执行记录；人工修复请先采证再确认关单")
        alert_name, instance = _alert_context(case)
        verdict = result if req.auto_check else await _recovery_verdict(alert_name, instance)
        if not _fresh_bound_verdict(case, verdict):
            raise HTTPException(status_code=409, detail="缺少本工单目标的新鲜恢复证据，不能关单")
        req.verification = {"execution_source": "platform", "evidence": verdict}
    if req.passed and req.execution_source == "external_manual":
        saved_verdict = (case.verification or {}).get("evidence") or {}
        if req.auto_check and _fresh_bound_verdict(case, req.verification.get("auto_check", {})):
            saved_verdict = dict(req.verification["auto_check"])
        if case.status is not TeamStatus.APPROVED:
            raise HTTPException(status_code=409, detail="人工修复仅允许已批准工单确认")
        if not _fresh_bound_verdict(case, saved_verdict):
            raise HTTPException(status_code=422, detail="人工修复关单需要先自动采证通过")
        req.verification = {
            **req.verification, "execution_source": "external_manual",
            "evidence": saved_verdict, "confirmed_by": req.actor,
        }
    if not req.passed:
        workflow.record(case, TeamStatus.FAILED, actor=req.actor, action="verify",
                        detail=req.note or "验证未通过", verification={"result": "验证未通过"})
        _remember(case)
        store.save(case)
        return _payload(case, store)

    # 处置方案是只读命令（inspect / get / ps）时走不了白名单执行，
    # 允许「已批准」直接进验证；先补一条 approved → verifying 的迁移，再交给编排器关单。
    if case.status is TeamStatus.APPROVED:
        workflow.record(
            case, TeamStatus.VERIFYING, actor=req.actor, action="verify",
            detail=req.note or "跳过执行：人工核查后直接验证",
            verification=req.verification,
        )

    from_status = case.status.value
    original_approval = dict(case.approval or {})
    case.verification = dict(req.verification)
    case = await orchestrator.approve(
        case, approved_by=req.actor, verification=req.verification, note=req.note,
    )
    if original_approval.get("approved"):
        case.approval = original_approval
    # 编排器内部完成 closing → closed，这里补齐这两条审计
    workflow.append_entry(case, from_status, "closing", actor=req.actor, action="verify",
                          detail=req.note or "验证通过，进入复盘关单", verification=req.verification)
    if case.status is TeamStatus.CLOSED:
        workflow.append_entry(case, "closing", "closed", actor=req.actor, action="close",
                              detail="复盘岗已出报告，工单关闭")
    if case.status is TeamStatus.CLOSED:
        alerts.resolve_for_case(case.case_id, req.actor, req.note or "验证通过并关单")
    _remember(case)
    store.save(case)
    return _payload(case, store)



def check_executor_binding(case: TeamCase, actor: str) -> None:
    """已批准工单只能由记录的审批人执行，防止用请求体 actor 伪造审批。"""
    if case.status is not TeamStatus.APPROVED:
        return
    approver = str((case.approval or {}).get("approved_by") or "")
    if not approver:
        raise HTTPException(status_code=409, detail="工单缺少审批记录，不能执行")
    if approver != actor:
        raise HTTPException(
            status_code=409,
            detail=f"执行人与审批人不一致（审批人 {approver}），需重新审批",
        )


class ApproveExecRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    note: str = Field(default="", max_length=2000)


_WHITELIST_RE = None


@router.post("/{case_id}/approve-execute")
async def approve_and_execute(
    case_id: str,
    req: ApproveExecRequest,
    orchestrator: Orchestrator = Depends(get_orchestrator),
    store: TicketStore = Depends(get_store),
) -> dict:
    async with _execution_lock_for(case_id):
        return await _approve_and_execute_locked(case_id, req, orchestrator, store)


async def _approve_and_execute_locked(
    case_id: str, req: ApproveExecRequest, orchestrator: Orchestrator, store: TicketStore,
) -> dict:
    """一键审批执行在同一工单锁内完成预检、迁移与执行。"""
    from app import evidence
    from app.actions import ActionError, build_command, execute

    case = _fetch(case_id, store)
    # APPROVED 也放行：前端在已批准状态下同样提供「批准并执行/重试」按钮，
    # 演练模式跑完后工单就停在 approved，用户再点一次不该被 409 挡住
    if case.status not in {TeamStatus.AWAITING_APPROVAL, TeamStatus.APPROVED, TeamStatus.FAILED}:
        raise HTTPException(status_code=409, detail=f"当前状态不可批准执行：{case.status.value}")

    steps = ((case.remediation or {}).get("steps") or [])
    # 不能只看 steps[0]：真实方案常是「S1 核查 + S2 修复」，必须挑出真正的写操作
    picked = checks.pick_write_step(steps)
    if not picked:
        raise HTTPException(
            status_code=422,
            detail="该方案的任何步骤都不是白名单写操作（仅支持 docker restart/start/stop），请走只读核查或人工处理",
        )
    if case.status is TeamStatus.FAILED:
        raise HTTPException(status_code=409, detail="一键执行不重试失败工单，请人工复核后重新提单")
    action = {"restart": "restart_container", "start": "start_container", "stop": "stop_container"}[picked["verb"]]
    container = picked["container"]
    command = picked["command"]

    check_executor_binding(case, req.actor)

    # 告警上下文：用于判定「这条告警还在不在」
    alert_name = instance = ""
    if case.alert_id:
        for a in alerts.load_all():
            if a.get("id") == case.alert_id:
                alert_name = a.get("alertname") or ""
                instance = a.get("instance") or ""
                break

    try:
        build_command(action, {"container": container})
    except ActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    from app.preflight import PreflightError, check_static
    try:
        check_static(case, action, {"container": container})
    except PreflightError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # 1) 批准
    if case.status is TeamStatus.AWAITING_APPROVAL:
        case.approval = {"approved": True, "approved_by": req.actor,
                         "at": workflow._now(), "note": req.note or "批准并执行"}
        workflow.record(case, TeamStatus.APPROVED, actor=req.actor, action="approve",
                        detail=req.note or "一键批准并执行")

    # 2) 执行前采证
    before = await evidence.snapshot(alert_name, instance)
    workflow.record(case, TeamStatus.EXECUTING, actor=req.actor, action="execute",
                    detail=f"{action} · {command}")
    _remember(case)
    store.save(case)

    # 3) 执行
    record = await asyncio.to_thread(
        execute, action, {"container": container},
        case_id=case.case_id, approved_by=req.actor, note=req.note or "一键批准并执行",
        force_dry_run=True,
    )
    case.remediation.setdefault("execution_records", []).append(record)

    if record.get("dry_run"):
        workflow.append_entry(case, "executing", "approved", actor=req.actor, action="execute",
                              detail="演练模式：命令未真正执行，不自动关单", result=record)
        case.status = TeamStatus.APPROVED
        _remember(case)
        store.save(case)
        return {**_payload(case, store), "execution": record, "auto_closed": False,
                "evidence": {"before": before, "verdict": {"passed": False, "conclusive": False,
                                                           "reasons": ["演练模式：未真正执行，不做判定"]}}}

    if record.get("exit_code") != 0:
        workflow.record(case, TeamStatus.FAILED, actor=req.actor, action="execute",
                        detail="命令执行失败", result=record)
        _remember(case)
        store.save(case)
        return {**_payload(case, store), "execution": record, "auto_closed": False,
                "evidence": {"before": before, "verdict": {"passed": False, "conclusive": True,
                                                           "reasons": [f"命令退出码 {record.get('exit_code')}"]}}}

    # 4) 待验证 → 连采两次证
    workflow.record(case, TeamStatus.VERIFYING, actor=req.actor, action="execute",
                    detail="命令执行成功，开始自动采证", result=record)
    _remember(case)
    store.save(case)
    verdict = await _recovery_verdict(alert_name, instance)
    auto_closed = await _close_on_evidence(
        case, orchestrator, actor=req.actor, verdict=verdict, note="执行后采证通过",
    )

    _remember(case)
    store.save(case)
    return {**_payload(case, store), "execution": record, "auto_closed": auto_closed,
            "evidence": {"before": before, "verdict": verdict}}


class ActorNoteRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    note: str = Field(default="", max_length=2000)


def _alert_context(case: TeamCase) -> tuple[str, str]:
    """从告警中心找回这张工单对应的 alertname / instance，供采证判定。"""
    if not case.alert_id:
        return "", ""
    for a in alerts.load_all():
        if a.get("id") == case.alert_id:
            return a.get("alertname") or "", a.get("instance") or ""
    return "", ""


_ACTIONABLE_STATUSES = {
    TeamStatus.AWAITING_APPROVAL, TeamStatus.APPROVED, TeamStatus.VERIFYING, TeamStatus.FAILED,
}


def _fresh_bound_verdict(case: TeamCase, verdict: dict[str, Any]) -> bool:
    """Require fresh evidence bound to this case's server-side alert target."""
    alert_name, instance = _alert_context(case)
    checked_at = str(verdict.get("checked_at") or "")
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(checked_at)).total_seconds()
    except (TypeError, ValueError):
        return False
    return (
        bool(alert_name and instance)
        and verdict.get("passed") is True
        and verdict.get("conclusive") is True
        and verdict.get("alertname") == alert_name
        and verdict.get("instance") == instance
        and 0 <= age <= 300
    )


async def _recovery_verdict(alert_name: str, instance: str, *, fallback_gap: float = 15.0) -> dict[str, Any]:
    """症状探针优先；只有没有探针时才回退到两次采样。

    探针存在但不通过时**不能**回退——否则等于用滞后指标做第二意见。
    """
    from app.config import get_settings
    from app.recovery import RecoveryChecker
    from tools.prometheus import PrometheusClient

    check = await RecoveryChecker(
        PrometheusClient(),
        interval_s=get_settings().recovery_interval_s,
        max_wait_s=get_settings().recovery_max_wait_s,
    ).wait_recovered(alert_name, instance=instance)

    return {
        "passed": check.passed,
        "conclusive": check.passed and check.mode == "probe",
        "mode": check.mode,
        "alertname": alert_name,
        "instance": instance,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "reasons": [check.reason],
        "before": None,
        "after": check.to_dict(),
    }


def _platform_execution(case: TeamCase) -> dict[str, Any] | None:
    """只有本工单已审计的真实写动作才可触发自动关单。"""
    commands = {str(s.get("command", "")).strip() for s in (case.remediation or {}).get("steps", [])}
    transitions = {
        (str((t.get("result") or {}).get("id")), str((t.get("result") or {}).get("command")))
        for t in case.transitions if t.get("to") == TeamStatus.VERIFYING.value and t.get("action") == "execute"
    }
    if case.status is not TeamStatus.VERIFYING:
        return None
    records = (case.remediation or {}).get("execution_records") or []
    if not records:
        return None
    record = records[-1]
    if not (record.get("id") and record.get("case_id") == case.case_id
            and record.get("action") in {"restart_container", "start_container"}
            and record.get("risk") in {"medium", "high"}
            and record.get("dry_run") is False and record.get("exit_code") == 0
            and record.get("command") in commands
            and (str(record["id"]), str(record["command"])) in transitions):
        return None
    from app.assets import AssetError, Registry
    from app.config import get_settings

    _, instance = _alert_context(case)
    container = (record.get("params") or {}).get("container")
    if not instance or not container:
        return None
    verb = "restart" if record["action"] == "restart_container" else "start"
    if record["command"] != f"docker {verb} {container}":
        return None
    try:
        registry = Registry.load(get_settings().assets_path)
    except AssetError:
        return None
    matches = [s for s in registry.services if s.runtime_type == "docker" and s.runtime_id == container]
    if len(matches) != 1 or matches[0].metrics_target != instance:
        return None
    try:
        executed_at = datetime.fromisoformat(str(record.get("at") or ""))
        age = (datetime.now(timezone.utc) - executed_at).total_seconds()
    except (TypeError, ValueError):
        return None
    return record if 0 <= age <= 300 else None


async def _close_on_evidence(
    case: TeamCase,
    orchestrator: Orchestrator,
    *,
    actor: str,
    verdict: dict[str, Any],
    note: str,
) -> bool:
    """采证通过后的统一关单路径：对齐状态机 → VERIFYING → orchestrator.approve（出复盘报告）→ CLOSED。

    不通过时把采证结果原样存进 verification（抽屉的「自动采证」表格要展示哪项没恢复），
    状态不动，等下一次人工介入。
    """
    if _fresh_bound_verdict(case, verdict) and _platform_execution(case):
        case.verification = {
            "basis": "自动采证（Prometheus 告警/抓取目标/实例 up）",
            "result": "；".join(verdict.get("reasons", [])[:8]),
            "checked_by": "系统",
            "checked_at": workflow._now(),
            "evidence": verdict,
        }
        try:
            original_approval = dict(case.approval or {})
            await orchestrator.approve(
                case, approved_by=actor, verification=case.verification, note=note,
            )
            if original_approval.get("approved"):
                case.approval = original_approval
        except Exception as exc:  # noqa: BLE001 - 复盘岗出错不能让工单悬死在 closing
            try:
                workflow.record(case, TeamStatus.FAILED, actor="系统", action="close_failed",
                                detail=f"自动关单失败（复盘岗出错）：{type(exc).__name__}")
            except workflow.TransitionError:
                pass
            _remember(case)
            raise HTTPException(status_code=502, detail=f"自动关单失败（复盘岗出错）：{exc}") from exc
        workflow.append_entry(case, "verifying", "closing", actor="系统", action="verify",
                              detail="自动采证通过，进入复盘", verification=case.verification)
        if case.status is TeamStatus.CLOSED:
            workflow.append_entry(case, "closing", "closed", actor="系统", action="close",
                                  detail="复盘岗已出报告，自动关单")
            alerts.resolve_for_case(case.case_id, "系统", "采证通过自动关单")
            return True
        return False
    case.verification = {
        "basis": "自动采证（Prometheus 告警/抓取目标/实例 up）",
        "result": "；".join(verdict.get("reasons", [])[:8]) or "采证数据不足，不判通过",
        "checked_by": "系统",
        "checked_at": workflow._now(),
        "evidence": verdict,
    }
    return False


@router.post("/{case_id}/run-check")
async def run_check(
    case_id: str,
    req: ActorNoteRequest,
    store: TicketStore = Depends(get_store),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict:
    async with _execution_lock_for(case_id):
        return await _run_check_locked(case_id, req, store, orchestrator)


async def _run_check_locked(
    case_id: str,
    req: ActorNoteRequest,
    store: TicketStore,
    orchestrator: Orchestrator,
) -> dict:
    """第二档：只读核查命令平台代跑。

    解析得了 → 执行预注册只读动作（``| grep`` 的过滤在平台侧做，不进 shell）
    → 自动采证 → 通过自动关单；解析不了返回 422，前端按人工处理兜底。
    """
    from app.actions import ActionError, execute

    case = _fetch(case_id, store)
    if case.status not in _ACTIONABLE_STATUSES:
        raise HTTPException(status_code=409, detail=f"当前状态不可核查：{case.status.value}")

    steps = ((case.remediation or {}).get("steps") or [])
    # 同样不能只看 steps[0]：挑第一个能解析的只读核查步骤
    picked = checks.pick_check_step(steps)
    if not picked:
        raise HTTPException(status_code=422, detail="该方案的步骤里没有平台认识的只读命令，请走人工处理")
    command = picked["command"]
    parsed = picked

    try:
        record = await asyncio.to_thread(
            execute, parsed["action"], parsed["params"],
            case_id=case.case_id, note="只读核查（平台代跑）",
        )
    except ActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    stdout = record.get("stdout") or ""
    if parsed["grep"]:
        stdout = checks.filter_lines(stdout, parsed["grep"])

    workflow.append_entry(case, case.status.value, case.status.value, actor=req.actor,
                          action="run-check", detail=f"平台代跑：{command}",
                          result={**record, "stdout": stdout[:1500]})

    alert_name, instance = _alert_context(case)
    verdict = await _recovery_verdict(alert_name, instance, fallback_gap=8.0)
    auto_closed = await _close_on_evidence(
        case, orchestrator, actor=req.actor, verdict=verdict,
        note="核查完成，等待人工确认关单",
    )
    _remember(case)
    store.save(case)
    return {**_payload(case, store), "auto_closed": auto_closed,
            "auto_close_eligible": bool(_platform_execution(case)),
            "requires_manual_confirmation": case.status is TeamStatus.APPROVED and _fresh_bound_verdict(case, verdict),
            "check": {"command": command, "action": parsed["action"],
                      "stdout": stdout[:3000], "exit_code": record.get("exit_code"),
                      "dry_run": bool(record.get("dry_run"))},
            "evidence": {"verdict": verdict}}


@router.post("/{case_id}/verify-auto")
async def verify_auto(
    case_id: str,
    req: ActorNoteRequest,
    store: TicketStore = Depends(get_store),
    orchestrator: Orchestrator = Depends(get_orchestrator),
) -> dict:
    async with _execution_lock_for(case_id):
        return await _verify_auto_locked(case_id, req, store, orchestrator)


async def _verify_auto_locked(
    case_id: str,
    req: ActorNoteRequest,
    store: TicketStore,
    orchestrator: Orchestrator,
) -> dict:
    """第三档兜底：非标命令人工处理后，点一下自动采证。

    不执行任何命令，也不需要人填任何数据：平台自己比对 Prometheus 指标，
    通过才关单，不通过把没恢复的项列出来。
    """
    case = _fetch(case_id, store)
    if case.status not in _ACTIONABLE_STATUSES:
        raise HTTPException(status_code=409, detail=f"当前状态不可采证：{case.status.value}")

    alert_name, instance = _alert_context(case)
    verdict = await _recovery_verdict(alert_name, instance)
    workflow.append_entry(case, case.status.value, case.status.value, actor=req.actor,
                          action="verify-auto", detail="人工处理后自动采证")
    auto_closed = await _close_on_evidence(
        case, orchestrator, actor=req.actor, verdict=verdict,
        note="采证通过，检查真实平台执行后关单",
    )
    _remember(case)
    store.save(case)
    return {**_payload(case, store), "auto_closed": auto_closed,
            "auto_close_eligible": bool(_platform_execution(case)),
            "requires_manual_confirmation": case.status is TeamStatus.APPROVED and _fresh_bound_verdict(case, verdict),
            "evidence": {"verdict": verdict}}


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
    async with _execution_lock_for(case_id):
        return await _decide_case_locked(case_id, req, store)


async def _decide_case_locked(case_id: str, req: DecisionRequest, store: TicketStore) -> dict:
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
