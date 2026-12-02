"""三岗协同的 HTTP 入口。

与 `/diagnose`（单 Agent）并列，便于做"单岗 vs 三岗"对照：
同一个输入框、同一条告警，分别打两个接口。
"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app import action_ledger, alerts, checks, evidence, workflow
from app.switches import effective_switches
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
    """每次请求/任务创建独立实例；测试通过 dependency_overrides 注入假执行器。

    三岗任务的单次预算账本挂在 LLM client 上。若复用进程级实例，并发 run
    会把彼此的花费累加到同一账本，导致正常工单被误判“预算超限”。
    """
    runtime = get_runtime()
    if not runtime.key_configured():
        raise HTTPException(
            status_code=503,
            detail="未配置当前模型档位的 Key：三岗各要调用一次模型，无法运行",
        )
    return Orchestrator(
        ReactRoleRunner.build(runtime.build_client(), build_default_registry(), event_sink=jobs.emit),
        event_sink=jobs.emit,
    )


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


_JOB_TERMINAL = {
    TeamStatus.CLOSED, TeamStatus.REJECTED, TeamStatus.CANCELLED, TeamStatus.ABORTED,
}


def check_alert_job_guard(alert_id: str, store: TicketStore) -> None:
    """同一告警已有活动工单或已恢复时，禁止再开新案。

    自动开案白名单只能约束 webhook；企业微信批量/人工点击仍可能对同一告警
    再开一张。这里做统一入口护栏，避免重复诊断、预算被耗光。
    """
    if not alert_id:
        return
    alert = next((a for a in alerts.load_all() if a.get("id") == alert_id), None)
    if alert is None:
        return
    state = str(alert.get("state") or "").lower()
    status = str(alert.get("status") or "").lower()
    if state in {"resolved", "ignored"} or status == "resolved":
        raise HTTPException(status_code=409, detail="告警已恢复或已忽略，不再开案；请刷新告警列表")
    case_id = str(alert.get("case_id") or "")
    if case_id:
        existing = store.load(case_id)
        if existing is not None and existing.status not in _JOB_TERMINAL:
            raise HTTPException(
                status_code=409,
                detail=f"该告警已有处理工单 {case_id}，请直接打开该工单",
            )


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
    check_alert_job_guard(req.alert_id, store)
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
    check_alert_job_guard(req.alert_id, store)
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
    alerts.resolve_for_case(case.case_id, req.actor, req.reason)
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
    manual_override: bool = Field(default=False, description="目标不受诊断结论支持时的人工覆盖")
    override_reason: str = Field(default="", max_length=1000, description="人工覆盖理由（override 时必填）")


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
    case.approval = action_ledger.new_approval(req.actor, req.note)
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
    from app.actions import ActionError, build_command, ensure_executable, execute

    case = _fetch(case_id, store)
    if case.status not in {TeamStatus.APPROVED, TeamStatus.FAILED}:
        raise HTTPException(status_code=409, detail=f"当前状态不可执行：{case.status.value}")
    was_failed = case.status is TeamStatus.FAILED
    try:
        command, risk = build_command(req.action, req.params)
        ensure_executable()
    except ActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    steps = [str(s.get("command", "")).strip() for s in case.remediation.get("steps", [])]
    if steps and command not in steps:
        raise HTTPException(status_code=422, detail="动作与工单处置方案不一致，拒绝执行")
    from app.preflight import PreflightError, check_dynamic, check_static
    try:
        asset_id, target_id = check_static(case, req.action, req.params)
        if effective_switches().can_execute:
            await asyncio.to_thread(check_dynamic, case, req.action, req.params)
    except PreflightError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # 审批绑定与 unknown 禁重试必须在迁移到 executing 之前校验：
    # 否则校验失败会把工单卡在 executing，且重试守卫读到的是已迁移的状态。
    can_execute = effective_switches().can_execute
    real_write = can_execute and risk != "readonly"
    if real_write:
        check_approval_binding(case, req.actor)
        if was_failed and action_ledger.has_unknown(case.case_id):
            raise HTTPException(status_code=409, detail="存在结果未知的动作，禁止自动重试；请先人工对账")
        evidence_overridden = check_evidence_discipline(case, override=req.manual_override, reason=req.override_reason)
        action_overridden = check_action_binding(case, str(req.params.get("container") or ""),
                                                  override=req.manual_override, reason=req.override_reason)
        if evidence_overridden or action_overridden:
            case.approval = {**(case.approval or {}), "manual_override": True, "override_reason": req.override_reason}

    try:
        workflow.record(case, TeamStatus.EXECUTING, actor=req.actor, action="execute",
                        detail=f"{req.action} · {command}")
    except workflow.TransitionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    # 迁移后立即落盘：执行要花几秒，期间再来一个请求不能读到「已批准」的旧快照
    _remember(case)
    store.save(case)

    ledger_action_id = ""
    if real_write:
        prepared = action_ledger.prepare(
            case_id=case.case_id, asset_id=asset_id, environment=get_settings().env,
            target_id=target_id, action=req.action, command=command,
            approval=case.approval or {},
        )
        ledger_action_id = prepared["action_id"]
    record = await asyncio.to_thread(
        execute, req.action, req.params,
        case_id=case.case_id, approved_by=req.actor, note=req.note,
        force_dry_run=not can_execute,
    )
    if ledger_action_id:
        _record_ledger_result(record, ledger_action_id, str((case.approval or {}).get("approval_id") or ""))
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
        detail = ("动作结果未知，待人工对账；禁止自动重试"
                  if record.get("ledger_result") == "unknown" else "命令执行失败")
        workflow.record(case, TeamStatus.FAILED, actor=req.actor, action="execute",
                        detail=detail, result=record)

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
    if req.passed and not req.verification and not req.auto_check:
        raise HTTPException(status_code=422, detail="verification 不能为空：没有依据的关单不算关单")

    # 自动恢复验证：查症状，不查告警状态。
    # 告警状态要等整个 rate/increase 窗口滑过去才变 resolved，
    # 拿它当恢复依据会把工单永久卡在「已批准」。
    if req.auto_check and req.passed:
        if not req.alertname:
            raise HTTPException(status_code=422, detail="auto_check 需要提供 alertname")
        from app.recovery import RecoveryChecker
        from tools.prometheus import PrometheusClient
        from app.config import get_settings

        result = await RecoveryChecker(
            PrometheusClient(),
            interval_s=get_settings().recovery_interval_s,
            max_wait_s=get_settings().recovery_max_wait_s,
        ).wait_recovered(req.alertname)
        if not result.passed:
            raise HTTPException(
                status_code=409,
                detail=f"自动恢复验证未通过：{result.reason}",
            )
        req.verification = {**(req.verification or {}), "auto_check": result.to_dict()}

    if req.passed and req.execution_source != "external_manual":
        if not _platform_execution(case):
            raise HTTPException(status_code=422, detail="未发现本工单真实执行记录；人工修复请先采证再确认关单")
        saved_verdict = (case.verification or {}).get("evidence") or {}
        req.verification = {**req.verification, "execution_source": "platform"}
        if saved_verdict.get("passed") is True and saved_verdict.get("conclusive") is True:
            req.verification["evidence"] = saved_verdict
    if req.execution_source == "external_manual":
        saved_verdict = (case.verification or {}).get("evidence") or {}
        if req.auto_check and req.verification.get("auto_check", {}).get("passed") is True:
            probe = req.verification["auto_check"]
            saved_verdict = {"passed": True, "conclusive": True, "mode": probe.get("mode"),
                             "reasons": [probe.get("reason", "自动恢复探针通过")]}
        if case.status is not TeamStatus.APPROVED:
            raise HTTPException(status_code=409, detail="人工修复仅允许已批准工单确认")
        if not (saved_verdict.get("passed") is True and saved_verdict.get("conclusive") is True):
            raise HTTPException(status_code=422, detail="人工修复关单需要先自动采证通过")
        req.verification = {
            **req.verification, "execution_source": "external_manual",
            "evidence": saved_verdict, "confirmed_by": req.actor,
        }
    if not req.passed:
        reason = req.note or "验证未通过"
        case.verification = {
            **(req.verification or {}),
            "close_blocked": True,
            "blocked_reason": f"业务未恢复，工单保持打开、不自动重试，需人工接管。原因：{reason}",
        }
        workflow.record(case, TeamStatus.FAILED, actor=req.actor, action="verify",
                        detail=reason, verification=case.verification)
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


def check_approval_binding(case: TeamCase, actor: str) -> None:
    """r9：写动作执行前必须存在带 approval_id 的有效审批，且执行人等于审批人。"""
    approval = case.approval or {}
    if not approval.get("approved"):
        raise HTTPException(status_code=409, detail="工单缺少审批记录，不能执行")
    approver = str(approval.get("approved_by") or "")
    if not approver:
        raise HTTPException(status_code=409, detail="工单缺少审批人，不能执行")
    if approver != actor:
        raise HTTPException(
            status_code=409,
            detail=f"执行人与审批人不一致（审批人 {approver}），需重新审批",
        )
    if not approval.get("approval_id"):
        raise HTTPException(status_code=409, detail="审批缺少 approval_id 绑定，请重新审批")
    if action_ledger.approval_expired(approval):
        raise HTTPException(status_code=409, detail="审批已过期，请重新审批")


def _norm_component(s: Any) -> str:
    s = str(s or "").split(":")[0].strip().lower()
    return s[3:] if s.startswith("ms-") else s


def check_action_binding(case: TeamCase, target: str, *, override: bool, reason: str) -> bool:
    """门禁1/P1-4：执行目标必须由诊断结论支持，否则禁止一键覆盖结论。

    支持候选 = root_cause + proposed_actions.target。人工 override 须填理由。
    返回是否使用了人工 override（供路由记录 manual_override）。
    """
    d = case.diagnosis or {}
    rc = _norm_component(d.get("root_cause"))
    proposed = {
        _norm_component(a.get("target"))
        for a in (d.get("proposed_actions") or [])
        if isinstance(a, dict) and a.get("target")
    }
    proposed.discard("")
    t = _norm_component(target)
    supported = (t == rc) or (bool(rc) and t in rc)
    unknown_roots = {"none", "unknown", "n/a", "na", "", "证据不足，无法确定根因", "未命名根因"}
    if rc in unknown_roots:
        supported = t in proposed
    if supported:
        return False
    if not override:
        if rc in unknown_roots and not proposed:
            raise HTTPException(status_code=409, detail="诊断未定位根因组件，禁止一键写执行；如确需处置请人工 override 并填写理由")
        raise HTTPException(
            status_code=409,
            detail=f"执行目标 {target} 不在诊断支持候选（root_cause={d.get('root_cause')}）中，禁止覆盖结论；如确需请人工 override 并填写理由",
        )
    if not reason.strip():
        raise HTTPException(status_code=422, detail="人工 override 必须填写理由")
    return True


def check_evidence_discipline(case: TeamCase, *, override: bool, reason: str) -> bool:
    """门禁2：历史证据当根因、当前告警冲突、无当前证据 → 禁止执行。"""
    d = (case.diagnosis or {}).get("evidence_discipline") or {}
    if not d.get("block_action"):
        return False
    if not override:
        problems = []
        if d.get("historical_only_root_cause"):
            problems.append("根因仅由历史证据支撑")
        if d.get("evidence_conflicts"):
            problems.append("存在与排除项冲突的当前 firing 告警")
        if d.get("no_current_evidence"):
            problems.append("没有任何当前/近期证据")
        raise HTTPException(status_code=409, detail="证据纪律拦截：" + "；".join(problems) + "，禁止执行；如确需人工 override 请填写理由")
    if not reason.strip():
        raise HTTPException(status_code=422, detail="人工 override 必须填写理由")
    return True


def _record_ledger_result(record: dict[str, Any], action_id: str, approval_id: str) -> None:
    """执行返回后补记账本回执；exit_code=-1 表示没有可靠回执，标记 unknown。"""
    exit_code = record.get("exit_code")
    unknown = exit_code == -1
    result = "unknown" if unknown else ("success" if exit_code == 0 else "failed")
    reason = (record.get("stderr") or "无可靠回执") if unknown else ""
    action_ledger.complete(
        action_id,
        receipt={k: record.get(k) for k in ("id", "at", "exit_code", "stdout", "stderr", "elapsed_ms")},
        result=result,
        unknown_reason=reason,
    )
    record["action_id"] = action_id
    record["approval_id"] = approval_id
    record["ledger_result"] = result
    if reason:
        record["unknown_reason"] = reason


class ApproveExecRequest(BaseModel):
    actor: str = Field(min_length=1, max_length=64)
    note: str = Field(default="", max_length=2000)
    confirm_mismatch: bool = Field(default=False, description="目标与告警服务不一致时的二次确认")
    manual_override: bool = Field(default=False, description="目标不受诊断结论支持时的人工覆盖")
    override_reason: str = Field(default="", max_length=1000, description="人工覆盖理由（override 时必填）")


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
    alert_name = instance = alert_service = ""
    if case.alert_id:
        for a in alerts.load_all():
            if a.get("id") == case.alert_id:
                alert_name = a.get("alertname") or ""
                instance = a.get("instance") or ""
                alert_service = str(a.get("service") or "") or instance.split(":")[0]
                break

    # 目标与告警服务不一致 → 必须二次确认，防止一键修错目标（P0-1）
    def _norm_target(s: str) -> str:
        s = str(s or "").split(":")[0].strip().lower()
        return s[3:] if s.startswith("ms-") else s
    if alert_service and _norm_target(container) != _norm_target(alert_service) and not req.confirm_mismatch:
        raise HTTPException(
            status_code=409,
            detail=f"执行目标 {container} 与告警服务 {alert_service} 不一致，需二次确认后再执行",
        )

    try:
        _cmd, risk = build_command(action, {"container": container})
    except ActionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    from app.preflight import PreflightError, check_dynamic, check_static
    try:
        asset_id, target_id = check_static(case, action, {"container": container})
        if effective_switches().can_execute:
            await asyncio.to_thread(check_dynamic, case, action, {"container": container})
    except PreflightError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    # 门禁2：历史证据/冲突告警/无当前证据 → 禁止执行
    evidence_overridden = check_evidence_discipline(case, override=req.manual_override, reason=req.override_reason)
    # 门禁1/P1-4：执行目标必须由诊断结论支持，禁止一键覆盖结论（预检之后）
    overridden = check_action_binding(case, container, override=req.manual_override, reason=req.override_reason) or evidence_overridden

    # 1) 批准
    if case.status is TeamStatus.AWAITING_APPROVAL:
        case.approval = action_ledger.new_approval(req.actor, req.note or "批准并执行")
        workflow.record(case, TeamStatus.APPROVED, actor=req.actor, action="approve",
                        detail=req.note or "一键批准并执行")
    if overridden:
        case.approval = {**(case.approval or {}), "manual_override": True, "override_reason": req.override_reason}

    # 2) 执行前采证
    before = await evidence.snapshot(alert_name, instance)
    workflow.record(case, TeamStatus.EXECUTING, actor=req.actor, action="execute",
                    detail=f"{action} · {command}")
    _remember(case)
    store.save(case)

    # 3) 执行
    can_execute = effective_switches().can_execute
    ledger_action_id = ""
    if can_execute and risk != "readonly":
        check_approval_binding(case, req.actor)
        prepared = action_ledger.prepare(
            case_id=case.case_id, asset_id=asset_id, environment=get_settings().env,
            target_id=target_id, action=action, command=command,
            approval=case.approval or {},
        )
        ledger_action_id = prepared["action_id"]
    record = await asyncio.to_thread(
        execute, action, {"container": container},
        case_id=case.case_id, approved_by=req.actor, note=req.note or "一键批准并执行",
        force_dry_run=not can_execute,
    )
    if ledger_action_id:
        _record_ledger_result(record, ledger_action_id, str((case.approval or {}).get("approval_id") or ""))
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
        detail = ("动作结果未知，待人工对账；禁止自动重试"
                  if record.get("ledger_result") == "unknown" else "命令执行失败")
        workflow.record(case, TeamStatus.FAILED, actor=req.actor, action="execute",
                        detail=detail, result=record)
        _remember(case)
        store.save(case)
        return {**_payload(case, store), "execution": record, "auto_closed": False,
                "evidence": {"before": before, "verdict": {"passed": False, "conclusive": True,
                                                           "reasons": [f"命令退出码 {record.get('exit_code')}"]}}}

    # 4) 待验证 → 连采两次证
    workflow.record(case, TeamStatus.VERIFYING, actor=req.actor, action="execute",
                    detail="命令执行成功，开始自动采证", result=record)
    verdict = await _recovery_verdict(alert_name, instance, fallback_gap=15.0)
    basis = ("自动采证（业务探针）" if verdict.get("mode") == "business_probe"
             else "自动采证（Prometheus 告警/目标/实例 up）")
    case.verification = {
        "basis": basis,
        "result": "；".join(verdict.get("reasons", [])[:8]),
        "checked_by": "系统",
        "checked_at": workflow._now(),
        "evidence": verdict,
    }

    auto_closed = False
    if verdict.get("passed") and verdict.get("conclusive"):
        case = await orchestrator.approve(
            case, approved_by=req.actor, verification=case.verification,
            note="自动采证通过，自动关单",
        )
        workflow.append_entry(case, "verifying", "closing", actor="系统", action="verify",
                              detail="两次采样均恢复正常，自动进入复盘", verification=case.verification)
        if case.status is TeamStatus.CLOSED:
            workflow.append_entry(case, "closing", "closed", actor="系统", action="close",
                                  detail="复盘岗已出报告，自动关单")
            alerts.resolve_for_case(case.case_id, "系统", "执行后自动采证通过")
            auto_closed = True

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
    ).wait_recovered(alert_name)

    if check.mode == "unknown":
        verdict = await evidence.sample_twice(alert_name, instance, gap_s=fallback_gap)
        verdict.setdefault("reasons", []).insert(0, f"无探针（{check.reason}），回退两次采样")
        return verdict
    return {
        "passed": check.passed,
        "conclusive": True,
        "mode": check.mode,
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
    for record in reversed((case.remediation or {}).get("execution_records") or []):
        if (record.get("id") and record.get("case_id") == case.case_id
                and record.get("action") in {"restart_container", "start_container", "stop_container"}
                and record.get("risk") in {"medium", "high"}
                and record.get("dry_run") is False and record.get("exit_code") == 0
                and record.get("command") in commands
                and (str(record["id"]), str(record["command"])) in transitions):
            return record
    return None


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
    if verdict.get("passed") and verdict.get("conclusive") and _platform_execution(case):
        case.verification = {
            "basis": ("自动采证（业务探针）" if verdict.get("mode") == "business_probe"
                      else "自动采证（Prometheus 告警/抓取目标/实例 up）"),
            "result": "；".join(verdict.get("reasons", [])[:8]),
            "checked_by": "系统",
            "checked_at": workflow._now(),
            "evidence": verdict,
        }
        try:
            await orchestrator.approve(
                case, approved_by=actor, verification=case.verification, note=note,
            )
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
    reasons = "；".join(verdict.get("reasons", [])[:8]) or "采证数据不足，无法判定恢复"
    case.verification = {
        "basis": ("自动采证（业务探针）" if verdict.get("mode") == "business_probe"
                  else "自动采证（Prometheus 告警/抓取目标/实例 up）"),
        "result": reasons,
        "close_blocked": True,
        "blocked_reason": f"业务未恢复，工单保持打开、不自动重试，需人工接管。原因：{reasons}",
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
            "requires_manual_confirmation": bool(verdict.get("passed") and not auto_closed),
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
            "requires_manual_confirmation": bool(verdict.get("passed") and not auto_closed),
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
