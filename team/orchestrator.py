# -*- coding: utf-8 -*-
"""三岗编排骨架（平台版）。

只做内存状态机：按 intake → diagnosis → remediation →（人工审批）→ closure
调用注入的 `RoleRunner`，生成三段 handoff，并把岗位结果挂到 `TeamCase` 上。
不构造 LLM、不调用工具、不落工单文件——这些由 Runner 的实现负责。
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Callable, Protocol

from .evidence_audit import audit_diagnosis, false_positive_verdict
from .evidence_discipline import apply_evidence_discipline
from .roles import Handoff, Role, RolePhase, RoleResult


class TeamStatus(str, Enum):
    """工单在编排器里的生命周期。awaiting_approval 是人工介入点。"""

    INTAKE = "intake"
    DIAGNOSING = "diagnosing"
    REMEDIATING = "remediating"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    EXECUTING = "executing"
    VERIFYING = "verifying"
    CLOSING = "closing"
    CLOSED = "closed"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    ABORTED = "aborted"


@dataclass(frozen=True)
class RoleRequest:
    """编排器发给 Runner 的一次岗位调用请求。

    冻结字段保证 Runner 不能偷改请求；结构化上下文放在 `inputs` 里，
    由 Runner 决定怎么转成提示词或内核参数。
    """

    role: Role
    phase: RolePhase | None
    run_id: str
    parent_run_id: str | None
    instruction: str
    alert: str
    input_refs: tuple[str, ...] = ()
    inputs: dict = field(default_factory=dict)


class RoleRunner(Protocol):
    """岗位执行器接口。测试用 FakeRoleRunner，后续用 KernelRoleRunner 实现。"""

    async def run(self, request: RoleRequest) -> RoleResult: ...


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _attach_evidence_trace(case: TeamCase, diagnosis: RoleResult) -> None:
    """把诊断证据关联到实际工具调用步骤，避免只有结论没有出处。

    证据本身由模型按 evidence-v1 输出；这里不重新解释证据值，只根据
    evidence.tool 与 ReAct step.action 做可审计的引用关联。
    """
    by_tool: dict[str, list[str]] = {}
    for index, step in enumerate(diagnosis.steps or [], start=1):
        action = str(step.get("action") or "")
        if action and action != "final_answer":
            by_tool.setdefault(action, []).append(f"{case.case_id}/diagnosis#step-{index}")

    evidence = case.diagnosis.get("evidence") or []
    linked = 0
    for item in evidence:
        refs = by_tool.get(str(item.get("tool") or ""), [])
        if refs:
            item["trace_refs"] = refs[:3]
            linked += 1

    quality = case.diagnosis.get("evidence_quality")
    if isinstance(quality, dict):
        quality["trace_linked"] = linked
        quality["trace_link_ratio"] = round(linked / len(evidence), 3) if evidence else 0.0


@dataclass
class TeamCase:
    """一张工单在编排过程中的全部内存状态。``to_dict`` 可 JSON 序列化。"""

    case_id: str
    alert: str
    status: TeamStatus = TeamStatus.INTAKE
    created_at: str = field(default_factory=_now_iso)
    updated_at: str = field(default_factory=_now_iso)
    current_role: str = ""
    alert_id: str = ""
    priority: str = ""
    affected_services: list[str] = field(default_factory=list)
    role_runs: list[RoleResult] = field(default_factory=list)
    handoffs: list[Handoff] = field(default_factory=list)
    diagnosis: dict = field(default_factory=dict)
    remediation: dict = field(default_factory=dict)
    closure: dict = field(default_factory=dict)
    stop_reason: str = ""
    approval: dict = field(default_factory=dict)
    verification: dict = field(default_factory=dict)
    # 审批执行闭环的状态迁移审计：每次迁移都留操作人、时间、动作、结果、验证依据
    transitions: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "alert": self.alert,
            "status": self.status.value,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "current_role": self.current_role,
            "alert_id": self.alert_id,
            "priority": self.priority,
            "affected_services": list(self.affected_services),
            "role_runs": [r.to_dict() for r in self.role_runs],
            "handoffs": [h.to_dict() for h in self.handoffs],
            "diagnosis": dict(self.diagnosis),
            "remediation": dict(self.remediation),
            "closure": dict(self.closure),
            "stop_reason": self.stop_reason,
            "approval": dict(self.approval),
            "verification": dict(self.verification),
            "transitions": [dict(t) for t in self.transitions],
        }


# 每段岗位结果必须携带的最小字段；缺失即判定为失败，不把半成品当结论。
_REQUIRED_PAYLOAD: dict[tuple[Role, RolePhase | None], tuple[str, ...]] = {
    (Role.REVIEW_DISPATCH, RolePhase.INTAKE): ("priority", "affected_services"),
    (Role.DIAGNOSIS, None): ("root_cause",),
    # 处置岗只要求 summary：诊断结论是"无故障"时，steps 为空数组是合法结果
    (Role.REMEDIATION, None): ("summary",),
    (Role.REVIEW_DISPATCH, RolePhase.CLOSURE): ("report",),
}

_EXPECTED_HANDOFFS = (
    (Role.REVIEW_DISPATCH, Role.DIAGNOSIS),
    (Role.DIAGNOSIS, Role.REMEDIATION),
    (Role.REMEDIATION, Role.REVIEW_DISPATCH),
)


def _missing(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _sanitize_blocked_remediation(remediation: dict, reason: str) -> dict:
    """证据门禁禁止写执行时，移除可执行写步骤，但保留供审计。"""
    out = dict(remediation or {})
    kept, blocked = [], []
    for step in out.get("steps") or []:
        command = str((step or {}).get("command") or "").strip()
        if re.match(r"^docker\s+(?:restart|start|stop)\s+", command):
            blocked.append(step)
        else:
            kept.append(step)
    out["steps"] = kept
    out["approval_items"] = []
    out["requires_approval"] = False
    out["blocked_write_steps"] = blocked
    out["blocked_reason"] = reason
    pending = list(out.get("pending_checks") or [])
    pending.append(reason)
    out["pending_checks"] = list(dict.fromkeys(pending))
    return out


class Orchestrator:
    """三岗状态机。只依赖注入的 Runner，自身不碰模型和工具。"""

    def __init__(
        self,
        runner: RoleRunner,
        *,
        event_sink: Callable[[dict], None] | None = None,
    ) -> None:
        self.runner = runner
        self.event_sink = event_sink

    def _event(self, case: TeamCase, event_type: str, **data) -> None:
        """向实时观察者广播进度；观察者异常不能影响工单执行。"""
        case.updated_at = _now_iso()
        if self.event_sink is None:
            return
        event = {
            "type": event_type,
            "case_id": case.case_id,
            "at": case.updated_at,
            "status": case.status.value,
            **data,
        }
        try:
            self.event_sink(event)
        except Exception:  # noqa: BLE001 - 可视化失败不能拖垮处置主链路
            pass

    async def start(
        self,
        alert: str,
        *,
        case_id: str | None = None,
        alert_id: str = "",
    ) -> TeamCase:
        """走完调度→诊断→处置，停在 awaiting_approval，绝不自动执行处置。"""
        case = TeamCase(case_id=case_id or _new_case_id(), alert=alert, alert_id=alert_id)
        case.current_role = "review_dispatch"
        self._event(case, "case_started", alert=alert, alert_id=alert_id)

        case.status = TeamStatus.INTAKE
        intake_run = f"{case.case_id}/intake"
        intake = await self._call(
            case, Role.REVIEW_DISPATCH, RolePhase.INTAKE,
            run_id=intake_run, parent_run_id=None,
            instruction=f"研判告警并派单：{alert}",
            inputs={"alert": alert},
        )
        if intake is None:
            return case
        case.priority = str(intake.payload["priority"])
        case.affected_services = list(intake.payload["affected_services"])
        h1 = self._handoff(
            case, Role.REVIEW_DISPATCH, Role.DIAGNOSIS,
            instruction=f"定位根因：{alert}", result=intake,
            parent_run_id=None, input_refs=[],
        )

        case.status = TeamStatus.DIAGNOSING
        diag_run = f"{case.case_id}/diagnosis"
        diagnosis = await self._call(
            case, Role.DIAGNOSIS, None,
            run_id=diag_run, parent_run_id=intake.run_id,
            instruction=h1.instruction, input_refs=[h1.id],
            inputs={"priority": case.priority,
                    "affected_services": list(case.affected_services),
                    "intake": dict(intake.payload)},
        )
        if diagnosis is None:
            return case
        # 证据标签与引用校验：补齐 metric/value/unit/source/at，
        # 把引用不到真实证据的 finding 移入 unverified。校验结果随工单落盘。
        case.diagnosis = audit_diagnosis(
            dict(diagnosis.payload),
            observed_at=case.updated_at or case.created_at,
        )
        from app import alerts as app_alerts
        case.diagnosis = apply_evidence_discipline(
            case.diagnosis, current_alerts=app_alerts.load_all(), case_alert_id=case.alert_id,
        )
        _attach_evidence_trace(case, diagnosis)
        diagnosis.payload = dict(case.diagnosis)
        partial = bool(case.diagnosis.get("partial"))
        discipline = case.diagnosis.get("evidence_discipline") or {}
        blocked = bool(discipline.get("block_action"))
        if partial or blocked:
            reason = "部分诊断" if partial else "证据纪律禁止写执行"
            rem_instruction = (
                f"{reason}：只给只读/观察建议与待确认项，不生成写动作；证据不足时明确说明"
            )
        else:
            rem_instruction = "依据根因给出分级处置方案，标出需人工审批的步骤"
        h2 = self._handoff(
            case, Role.DIAGNOSIS, Role.REMEDIATION,
            instruction=rem_instruction,
            result=diagnosis, parent_run_id=intake.run_id,
            input_refs=[h1.id],
        )

        case.status = TeamStatus.REMEDIATING
        rem_run = f"{case.case_id}/remediation"
        remediation = await self._call(
            case, Role.REMEDIATION, None,
            run_id=rem_run, parent_run_id=diagnosis.run_id,
            instruction=h2.instruction, input_refs=[h2.id],
            inputs={"diagnosis": dict(case.diagnosis)},
        )
        if remediation is None:
            return case
        case.remediation = dict(remediation.payload)
        if blocked:
            case.remediation = _sanitize_blocked_remediation(
                case.remediation,
                "证据纪律禁止写执行：已移除写步骤，请先补证或人工 override",
            )
        self._handoff(
            case, Role.REMEDIATION, Role.REVIEW_DISPATCH,
            instruction="审批与验证完成后汇总全过程并归档",
            result=remediation, parent_run_id=diagnosis.run_id,
            input_refs=[h2.id],
        )

        if not self._validate(case, expected_runs=3):
            return case
        case.status = TeamStatus.AWAITING_APPROVAL
        case.stop_reason = "awaiting_approval"
        return case

    async def auto_close_false_positive(
        self, case: TeamCase, *, min_confidence: float = 0.9, actor: str = "系统",
    ) -> bool:
        """高置信度误报自动关单：满足条件时不再要求人工点两次。

        仍走完整状态机（approved → closing → closed），并生成复盘报告；
        复盘岗失败时退回确定性文本，保证工单不会卡在 closing。
        """
        if case.status is not TeamStatus.AWAITING_APPROVAL:
            return False
        verdict = false_positive_verdict(case.diagnosis, case.remediation, min_confidence)
        if not verdict["eligible"]:
            return False

        # 延迟导入：app.workflow 依赖 team.orchestrator，模块级导入会成环
        from app import workflow

        confidence = verdict.get("confidence")
        detail = (
            f"高置信度误报自动关单：root_cause=none，confidence={confidence}，"
            f"处置步骤 0，证据 {verdict.get('evidence_total', 0)} 条"
        )
        try:
            workflow.record(
                case, TeamStatus.APPROVED, actor=actor,
                action="auto_approve", detail=detail,
            )
        except workflow.TransitionError:
            return False

        verification = {
            "basis": "诊断岗判定未发现故障（高置信度误报），证据引用已校验",
            "result": detail,
            "checked_by": actor,
            "checked_at": workflow._now(),
            "auto_closed": True,
            "evidence_quality": dict(case.diagnosis.get("evidence_quality") or {}),
        }
        self._event(case, "auto_close_started", detail=detail, verification=verification)

        # approve() 只接受「待审批 / 待验证」；先补一条 approved → verifying，
        # 让自动关单也留下与人工三步一致的审计链。
        try:
            workflow.record(
                case, TeamStatus.VERIFYING, actor=actor,
                action="auto_verify", detail=detail, verification=verification,
            )
        except workflow.TransitionError:
            return False

        try:
            await self.approve(case, approved_by=actor, verification=verification, note=detail)
        except Exception as exc:  # noqa: BLE001 - 复盘失败不能把工单留在中途
            self._event(case, "auto_close_closure_failed", error=f"{type(exc).__name__}: {exc}")

        if case.status is TeamStatus.CLOSED:
            self._backfill_close_transitions(case, actor=actor, detail=detail, verification=verification)
            return True

        # 复盘岗不可用：用确定性文本补一份报告，仍走状态机写审计
        if case.status is not TeamStatus.CLOSING:
            try:
                workflow.record(
                    case, TeamStatus.CLOSING, actor=actor,
                    action="close_without_action", detail=detail,
                    verification=verification,
                )
            except workflow.TransitionError:
                return False
        elif not any(t.get("to") == TeamStatus.CLOSING.value for t in case.transitions):
            workflow.append_entry(
                case, TeamStatus.VERIFYING.value, TeamStatus.CLOSING.value,
                actor=actor, action="close", detail=detail, verification=verification,
            )
        refs = [str(item.get("id")) for item in (case.diagnosis.get("evidence") or []) if item.get("id")]
        case.closure = {
            "report": (
                "【自动关单】诊断岗判定未发现故障（root_cause=none），"
                f"置信度 {confidence}，处置方案 0 步；平台未执行任何命令。"
                "证据引用与标签见 diagnosis.evidence。"
            ),
            "knowledge_candidate": {
                "title": "误报：" + (case.alert or "")[:60],
                "root_cause": "none",
                "evidence_refs": refs,
            },
            "auto_closed": True,
        }
        try:
            workflow.record(
                case, TeamStatus.CLOSED, actor=actor,
                action="closed", detail=detail, verification=verification,
            )
        except workflow.TransitionError:
            return False
        case.stop_reason = "closed"
        case.current_role = ""
        self._event(case, "case_closed", closure=dict(case.closure))
        return True

    @staticmethod
    def _backfill_close_transitions(
        case: TeamCase, *, actor: str, detail: str, verification: dict,
    ) -> None:
        """approve() 内部直接改状态、不写 transitions；自动关单成功后补齐两条审计。"""
        from app import workflow

        tos = {str(item.get("to")) for item in case.transitions}
        if TeamStatus.CLOSING.value not in tos:
            workflow.append_entry(
                case, TeamStatus.VERIFYING.value, TeamStatus.CLOSING.value,
                actor=actor, action="close", detail=detail, verification=verification,
            )
        if TeamStatus.CLOSED.value not in tos:
            workflow.append_entry(
                case, TeamStatus.CLOSING.value, TeamStatus.CLOSED.value,
                actor=actor, action="closed", detail=detail, verification=verification,
            )

    async def approve(
        self, case: TeamCase, *, approved_by: str, verification: dict, note: str = "",
    ) -> TeamCase:
        """人工审批 + 验证结果到位后，才跑 closure 并关单。"""
        if case.status not in {TeamStatus.AWAITING_APPROVAL, TeamStatus.VERIFYING}:
            raise ValueError(f"当前状态不可审批：{case.status.value}")
        if not approved_by or not verification:
            raise ValueError("approval 与 verification 均为必需输入")

        previous_approval = dict(case.approval or {})
        case.approval = {
            **previous_approval,
            "approved": True,
            "approved_by": previous_approval.get("approved_by") or approved_by,
            "at": previous_approval.get("at") or datetime.now(timezone.utc).astimezone().isoformat(),
            "note": previous_approval.get("note") or note,
        }
        case.verification = dict(verification)
        case.status = TeamStatus.CLOSING
        case.current_role = "review_dispatch"
        self._event(
            case, "approval_recorded",
            approved_by=approved_by, verification=dict(verification), note=note,
        )

        closure_run = f"{case.case_id}/closure"
        # facts：给复盘岗的事实清单，防止它把"方案里的步骤"叙述成"已执行的步骤"
        exec_records = (case.remediation or {}).get("execution_records") or []
        verdict = (case.verification or {}).get("evidence") or {}
        # 演练记录也算"执行过"的话复盘会写成真执行了，这里只认非 dry_run 的记录
        real_exec = [r for r in exec_records if not r.get("dry_run")]
        facts = {
            "platform_executed": bool(real_exec),
            "dry_run_only": bool(exec_records) and not real_exec,
            "executed_commands": [
                {"command": r.get("command"), "exit_code": r.get("exit_code"),
                 "dry_run": r.get("dry_run")}
                for r in exec_records
            ],
            "verification_basis": (case.verification or {}).get("basis", ""),
            "verdict_passed": verdict.get("passed"),
            "verdict_reasons": verdict.get("reasons", []),
        }
        closure = await self._call(
            case, Role.REVIEW_DISPATCH, RolePhase.CLOSURE,
            run_id=closure_run, parent_run_id=case.handoffs[-1].run_id,
            instruction=case.handoffs[-1].instruction,
            input_refs=[h.id for h in case.handoffs],
            inputs={
                "diagnosis": dict(case.diagnosis),
                "remediation": dict(case.remediation),
                "approval": dict(case.approval),
                "verification": dict(case.verification),
                "facts": facts,
            },
        )
        if closure is None:
            return case
        case.closure = dict(closure.payload)

        if not self._validate(case, expected_runs=4):
            return case
        case.status = TeamStatus.CLOSED
        case.stop_reason = "closed"
        case.current_role = ""
        self._event(case, "case_closed", closure=dict(case.closure))
        return case

    # ------------------------------------------------------------------
    async def _call(
        self, case: TeamCase, role: Role, phase: RolePhase | None, *,
        run_id: str, parent_run_id: str | None,
        instruction: str, inputs: dict, input_refs: list[str] | None = None,
    ) -> RoleResult | None:
        """调一次 Runner，校验身份与最小 payload；任何不符都中止并保留已有结果。"""
        request = RoleRequest(
            role=role, phase=phase, run_id=run_id, parent_run_id=parent_run_id,
            instruction=instruction, alert=case.alert,
            input_refs=tuple(input_refs or []), inputs=inputs,
        )
        case.current_role = role.value
        self._event(
            case, "role_started",
            role=role.value, phase=phase.value if phase else None,
            run_id=run_id, instruction=instruction,
        )
        try:
            result = await self.runner.run(request)
        except Exception as e:  # noqa: BLE001 - Runner 失败是预期状态之一
            self._abort(case, f"runner_error:{type(e).__name__}")
            self._event(
                case, "role_failed", role=role.value,
                phase=phase.value if phase else None,
                run_id=run_id, error=f"{type(e).__name__}: {e}",
            )
            return None

        self._event(
            case, "role_finished",
            role=role.value, phase=phase.value if phase else None,
            run_id=run_id, ok=result.ok, stop_reason=result.stop_reason,
            summary=result.summary, model=result.model,
            elapsed_ms=result.elapsed_ms, tokens=result.tokens,
            cost_usd=result.cost_usd, step_count=len(result.steps),
            error=result.error,
        )

        if result.role is not role:
            self._abort(case, f"role_mismatch:{result.role.value}")
            return None
        if result.run_id != run_id:
            self._abort(case, f"run_id_mismatch:{result.run_id}")
            return None
        if result.phase != phase:
            got = result.phase.value if result.phase else "none"
            self._abort(case, f"phase_mismatch:{got}")
            return None
        if not result.ok:
            case.role_runs.append(result)
            suffix = f":{result.stop_reason}" if result.stop_reason else ""
            self._abort(case, f"role_failed:{role.value}{suffix}")
            return None
        missing = [k for k in _REQUIRED_PAYLOAD[(role, phase)]
                   if _missing(result.payload.get(k))]
        steps = result.payload.get("steps")
        if steps is not None and not isinstance(steps, list):
            missing.append("steps_not_list")
        if missing:
            # 失败也要留下现场：否则事后只能看到一句 missing_payload，没法复盘
            result.ok = False
            result.stop_reason = result.stop_reason or "missing_payload"
            case.role_runs.append(result)
            self._abort(case, f"missing_payload:{','.join(missing)}")
            return None

        case.role_runs.append(result)
        return result

    def _handoff(
        self, case: TeamCase, from_role: Role, to_role: Role, *,
        instruction: str, result: RoleResult,
        parent_run_id: str | None, input_refs: list[str],
    ) -> Handoff:
        h = Handoff(
            id=f"H{len(case.handoffs) + 1}",
            from_role=from_role, to_role=to_role,
            instruction=instruction,
            artifact_ref=result.output_refs[0] if result.output_refs else None,
            run_id=result.run_id, parent_run_id=parent_run_id,
            input_refs=list(input_refs), output_refs=list(result.output_refs),
        )
        case.handoffs.append(h)
        return h

    def _validate(self, case: TeamCase, *, expected_runs: int) -> bool:
        """校验 handoff 顺序与角色结果条数；缺一不可，否则整单中止。"""
        pairs = [(h.from_role, h.to_role) for h in case.handoffs]
        ok = (
            pairs == list(_EXPECTED_HANDOFFS[:len(pairs)])
            and len(case.handoffs) == 3
            and len(case.role_runs) == expected_runs
        )
        if not ok:
            self._abort(case, "missing_handoff_or_result")
        return ok

    def _abort(self, case: TeamCase, reason: str) -> None:
        case.status = TeamStatus.ABORTED
        case.stop_reason = reason
        case.current_role = ""
        self._event(case, "case_aborted", reason=reason)


def _new_case_id() -> str:
    return f"C{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"


def new_case_id() -> str:
    """供异步任务先分配工单号，便于创建实时进度通道。"""
    return _new_case_id()
