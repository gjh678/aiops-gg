"""三岗协同：调度 → 诊断 → 处置 → 人工审批 → 复盘。

契约与编排器移植自 `kernel/aiops`，执行器换成平台版 `ReactAgent`
（见 `team.runner`）。单 Agent 基线仍然走 `agent.core.ReactAgent`，
两条路径共用同一个内核，消融实验才有可比性。
"""
from .orchestrator import Orchestrator, RoleRequest, TeamCase, TeamStatus
from .roles import Handoff, Role, RolePhase, RoleResult, RoleSpec, default_spec
from .runner import ReactRoleRunner, parse_payload, render_task, scope_registry

__all__ = [
    "Handoff",
    "Orchestrator",
    "ReactRoleRunner",
    "Role",
    "RolePhase",
    "RoleRequest",
    "RoleResult",
    "RoleSpec",
    "TeamCase",
    "TeamStatus",
    "default_spec",
    "parse_payload",
    "render_task",
    "scope_registry",
]
