# -*- coding: utf-8 -*-
"""三岗角色契约（平台版）。

答辩版 MVP 的第一层：把「谁在跑、跑在哪个阶段、上一步是谁交给我的」
变成可序列化、可落进 trace 的字段。

刻意不做的事：这里没有编排器、没有模型调用、没有工具绑定。
本文件只定义契约；谁按这些契约跑，由后续 orchestrator 决定。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum


class Role(str, Enum):
    """三个岗位。与 `ops/tickets/_template/ticket.three-role.json` 的中文标签对应。"""

    DIAGNOSIS = "diagnosis"                # 诊断岗
    REMEDIATION = "remediation"            # 处置岗
    REVIEW_DISPATCH = "review_dispatch"    # 复盘调度岗


class RolePhase(str, Enum):
    """只有复盘调度岗分两段跑：入口派单、出口复盘。其余岗位无阶段。"""

    INTAKE = "intake"
    CLOSURE = "closure"


class Organization(str, Enum):
    """组织形态。单 Agent 基线 vs 三岗协同——这是实验一的自变量。"""

    SINGLE_AGENT = "single_agent"
    MULTI_AGENT = "multi_agent"


ROLE_LABELS = {
    Role.DIAGNOSIS: "诊断岗",
    Role.REMEDIATION: "处置岗",
    Role.REVIEW_DISPATCH: "复盘调度岗",
}

# 只读取证工具。只有诊断岗持有；调度岗与处置岗一律不给远程运维工具。
READ_ONLY_TOOLS = (
    "query_metrics", "get_targets", "get_alerts",
    "list_containers", "get_container_logs", "query_logs",
    "list_processes", "check_disk_usage", "memory_detail",
    "cgroup_memory", "redis_health", "network_probe",
    "search_knowledge",
)


def _iso_now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat()


@dataclass(frozen=True)
class RoleSpec:
    """岗位的可执行定义：提示词版本、工具白名单、步数与预算上限。

    工具白名单是安全边界的一部分——处置岗的 `tools` 必须为空，
    它只产出审批方案，不持有任何远程执行能力。
    """

    role: Role
    phase: RolePhase | None = None
    label: str = ""
    prompt_version: str = "v1"
    toolset_version: str = "ops-v2"
    tools: tuple[str, ...] = ()
    max_steps: int = 12
    budget_usd: float = 0.02

    def __post_init__(self) -> None:
        if not self.label:
            object.__setattr__(self, "label", ROLE_LABELS[self.role])

    def to_dict(self) -> dict:
        d = asdict(self)
        d["role"] = self.role.value
        d["phase"] = self.phase.value if self.phase else None
        d["tools"] = list(self.tools)
        return d


@dataclass
class Handoff:
    """岗位交接消息。字段名对齐 ticket.three-role.json 的 `handoffs[]`。"""

    id: str
    from_role: Role
    to_role: Role
    instruction: str
    artifact_ref: str | None = None
    at: str = ""
    run_id: str = ""
    parent_run_id: str | None = None
    input_refs: list[str] = field(default_factory=list)
    output_refs: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.at:
            self.at = _iso_now()

    def to_dict(self) -> dict:
        d = asdict(self)
        d["from_role"] = self.from_role.value
        d["to_role"] = self.to_role.value
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Handoff":
        # 兼容旧 trace 里的 handoff_id；输出始终只用 id。
        return cls(
            id=d.get("id") or d["handoff_id"],
            from_role=Role(d["from_role"]),
            to_role=Role(d["to_role"]),
            instruction=d["instruction"],
            artifact_ref=d.get("artifact_ref"),
            at=d.get("at", ""),
            run_id=d.get("run_id", ""),
            parent_run_id=d.get("parent_run_id"),
            input_refs=list(d.get("input_refs") or []),
            output_refs=list(d.get("output_refs") or []),
        )


@dataclass
class RoleRunContext:
    """一次岗位运行的元数据，由调用方注入 `Kernel.run`。

    不注入时内核按单 Agent 跑（organization=single_agent），
    主循环本身不感知三岗，只把这些字段原样写进 trace。
    """

    role: Role
    run_id: str
    phase: RolePhase | None = None
    parent_run_id: str | None = None
    organization: Organization = Organization.MULTI_AGENT
    input_refs: list[str] = field(default_factory=list)
    output_refs: list[str] = field(default_factory=list)
    prompt_version: str = ""
    toolset_version: str = ""
    handoffs: list[Handoff] = field(default_factory=list)

    def to_dict(self, *, with_handoffs: bool = True) -> dict:
        d = {
            "role": self.role.value,
            "run_id": self.run_id,
            "phase": self.phase.value if self.phase else None,
            "parent_run_id": self.parent_run_id,
            "organization": self.organization.value,
            "input_refs": list(self.input_refs),
            "output_refs": list(self.output_refs),
            "prompt_version": self.prompt_version,
            "toolset_version": self.toolset_version,
        }
        if with_handoffs:
            d["handoffs"] = [h.to_dict() for h in self.handoffs]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "RoleRunContext":
        return cls(
            role=Role(d["role"]),
            run_id=d["run_id"],
            phase=RolePhase(d["phase"]) if d.get("phase") else None,
            parent_run_id=d.get("parent_run_id"),
            organization=Organization(d.get("organization", "multi_agent")),
            input_refs=list(d.get("input_refs") or []),
            output_refs=list(d.get("output_refs") or []),
            prompt_version=d.get("prompt_version", ""),
            toolset_version=d.get("toolset_version", ""),
            handoffs=[Handoff.from_dict(h) for h in (d.get("handoffs") or [])],
        )

    def trace_fields(self) -> dict:
        """摊平成 `TraceRecorder` 的关键字参数，字段名与 trace 一一对应。"""
        return {
            "run_id": self.run_id,
            "parent_run_id": self.parent_run_id,
            "role": self.role.value,
            "role_phase": self.phase.value if self.phase else None,
            "organization": self.organization.value,
            "handoffs": [h.to_dict() for h in self.handoffs],
            "prompt_version": self.prompt_version,
            "toolset_version": self.toolset_version,
        }


@dataclass
class RoleResult:
    """一次岗位运行的返回。编排器只读这个结构，不读模型自由文本。"""

    role: Role
    run_id: str
    ok: bool
    stop_reason: str = ""
    summary: str = ""
    output_refs: list[str] = field(default_factory=list)
    handoffs: list[Handoff] = field(default_factory=list)
    payload: dict = field(default_factory=dict)
    phase: RolePhase | None = None
    trace_path: str = ""
    # 每岗的耗时/令牌/成本：答辩要回答"三岗比单岗贵多少"
    elapsed_ms: float = 0.0
    tokens: int = 0
    cost_usd: float = 0.0
    model: str = ""
    # 可视化所需：岗位收到了什么、模型做了哪些工具调用、最终输出了什么
    input: dict = field(default_factory=dict)
    steps: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    error: str = ""
    error_info: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "role": self.role.value,
            "run_id": self.run_id,
            "phase": self.phase.value if self.phase else None,
            "ok": self.ok,
            "stop_reason": self.stop_reason,
            "summary": self.summary,
            "output_refs": list(self.output_refs),
            "handoffs": [h.to_dict() for h in self.handoffs],
            "payload": dict(self.payload),
            "trace_path": self.trace_path,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "tokens": self.tokens,
            "cost_usd": round(self.cost_usd, 8),
            "model": self.model,
            "input": dict(self.input),
            "steps": list(self.steps),
            "notes": list(self.notes),
            "error": self.error,
            "error_info": dict(self.error_info),
        }


_DEFAULT_SPECS: dict[tuple[Role, RolePhase | None], RoleSpec] = {
    # 复盘调度岗不持有远程运维工具：它只读告警与各岗产物，写审批工单。
    (Role.REVIEW_DISPATCH, RolePhase.INTAKE): RoleSpec(
        role=Role.REVIEW_DISPATCH, phase=RolePhase.INTAKE,
        prompt_version="dispatch-intake-v1", toolset_version="none",
        tools=(), max_steps=6, budget_usd=0.01,
    ),
    (Role.REVIEW_DISPATCH, RolePhase.CLOSURE): RoleSpec(
        role=Role.REVIEW_DISPATCH, phase=RolePhase.CLOSURE,
        prompt_version="dispatch-closure-v1", toolset_version="none",
        tools=(), max_steps=6, budget_usd=0.01,
    ),
    (Role.DIAGNOSIS, None): RoleSpec(
        role=Role.DIAGNOSIS, prompt_version="diagnosis-v1",
        tools=READ_ONLY_TOOLS, max_steps=20, budget_usd=0.05,
    ),
    # 处置岗不持有任何工具：它只出审批方案，写操作由人工执行。
    (Role.REMEDIATION, None): RoleSpec(
        role=Role.REMEDIATION, prompt_version="remediation-v1",
        toolset_version="none", tools=(), max_steps=6, budget_usd=0.01,
    ),
}


def default_spec(role: Role, phase: RolePhase | None = None) -> RoleSpec:
    """取岗位的默认契约；非法组合直接报错，不静默兜底。

    只有复盘调度岗分 intake/closure 两段，必须显式传 phase；
    诊断岗和处置岗无阶段，传 phase 一律视为调用方写错。
    """
    if role is Role.REVIEW_DISPATCH:
        if phase is None:
            raise ValueError("复盘调度岗必须指定 phase（intake 或 closure）")
        key = (role, phase)
    else:
        if phase is not None:
            raise ValueError(f"{role.value} 无阶段，不应传入 phase={phase!r}")
        key = (role, None)
    if key not in _DEFAULT_SPECS:
        raise ValueError(f"未定义的岗位组合：role={role.value} phase={phase!r}")
    return _DEFAULT_SPECS[key]
