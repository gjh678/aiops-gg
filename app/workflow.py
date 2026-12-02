# -*- coding: utf-8 -*-
"""工单审批与执行的显式状态机。

为什么要单独抽出来：以前「批准并执行」只调动作接口、「验证与关单」只调审批接口，
两条路径各自改状态，执行结果和验证记录容易对不上。这里把状态迁移收成唯一的入口：

    待审批 → 已批准 → 执行中 → 待验证 → 已完成
                      ↓          ↓
                   执行失败    验证失败（→ 执行失败）

    待审批 → 已拒绝 / 已取消（终态）

每次迁移都写一条审计：谁、什么时候、做了什么、命令返回了什么、验证依据是什么。
命令成功只代表命令返回成功，**不等于**故障恢复；只有带验证依据的迁移才能到 closed。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from team.orchestrator import TeamCase, TeamStatus

# 执行失败后最多再重试一次（首次执行 + 1 次重试）。
# 没有上限时，FAILED → EXECUTING → FAILED 可以把同一条命令无限重放。
MAX_EXECUTION_ATTEMPTS = 2

# 允许的迁移：from → 可去的 to
ALLOWED: dict[TeamStatus, set[TeamStatus]] = {
    TeamStatus.AWAITING_APPROVAL: {TeamStatus.APPROVED, TeamStatus.REJECTED, TeamStatus.CANCELLED},
    # 允许跳过执行直接验证：命令在页外已执行（如人工在服务器上操作），但验证依据仍必需
    # CLOSING：处置岗判定「无需处置」（steps 为空）时必须有关闭出路，
    # 否则工单永远卡在 approved、告警永远不恢复
    TeamStatus.APPROVED: {TeamStatus.EXECUTING, TeamStatus.VERIFYING, TeamStatus.CLOSING, TeamStatus.FAILED, TeamStatus.CANCELLED},
    # EXECUTING → APPROVED 只给「演练模式没真正执行」用，由 record() 里的 dry_run 守卫兜底
    TeamStatus.EXECUTING: {TeamStatus.VERIFYING, TeamStatus.FAILED, TeamStatus.APPROVED},
    TeamStatus.VERIFYING: {TeamStatus.CLOSING, TeamStatus.FAILED},
    TeamStatus.FAILED: {TeamStatus.EXECUTING},  # 只允许重试一次，见 MAX_EXECUTION_ATTEMPTS
    # 兼容老数据：这些状态直接关单的老路径
    TeamStatus.CLOSING: {TeamStatus.CLOSED, TeamStatus.FAILED},
    TeamStatus.CLOSED: set(),
    TeamStatus.REJECTED: set(),
    TeamStatus.CANCELLED: set(),
    # 编排器内部中止（任一岗位失败）也必须能落到终态：
    # 之前 ABORTED 不在表里也不在 LABELS 里，前端 stepper 渲染成一个空白状态。
    TeamStatus.ABORTED: set(),
}

# 每个状态在页面上的中文名与顺序（前端 stepper 也用这份定义）
LABELS: dict[str, str] = {
    "awaiting_approval": "待审批",
    "approved": "已批准",
    "executing": "执行中",
    "verifying": "待验证",
    "closed": "已完成",
    "failed": "执行失败",
    "rejected": "已拒绝",
    "cancelled": "已取消",
    "aborted": "已中止",
}


class TransitionError(ValueError):
    """非法迁移。"""


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def execution_attempts(case: TeamCase) -> int:
    """已发生的真实执行次数（演练模式不计入），用于限制失败重试。"""
    count = 0
    for entry in case.transitions:
        if entry.get("to") != TeamStatus.EXECUTING.value:
            continue
        if (entry.get("result") or {}).get("dry_run"):
            continue
        count += 1
    return count


def record(
    case: TeamCase,
    to: TeamStatus,
    *,
    actor: str,
    action: str,
    detail: str = "",
    result: dict[str, Any] | None = None,
    verification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行一次状态迁移并留痕；不合法就抛 TransitionError。"""
    frm = case.status
    if to is not frm and to not in ALLOWED.get(frm, set()):
        raise TransitionError(f"不允许的迁移：{frm.value} → {to.value}")

    # 只有演练模式（没有真的执行）才允许从「执行中」退回「已批准」。
    # 真实命令一旦发出去，就只能走向验证或失败，不能装作没发生。
    if frm is TeamStatus.EXECUTING and to is TeamStatus.APPROVED:
        if not (result or {}).get("dry_run"):
            raise TransitionError("真实执行不可退回已批准；只有演练模式（dry_run）可以")

    # 失败重试上限：避免 FAILED → EXECUTING → FAILED 无限重放同一条命令
    if frm is TeamStatus.FAILED and to is TeamStatus.EXECUTING:
        if execution_attempts(case) >= MAX_EXECUTION_ATTEMPTS:
            raise TransitionError(
                f"执行失败后最多重试 {MAX_EXECUTION_ATTEMPTS - 1} 次，已达上限，请人工介入"
            )

    entry: dict[str, Any] = {
        "at": _now(),
        "from": frm.value,
        "to": to.value,
        "actor": actor or "未知",
        "action": action,
        "detail": detail,
    }
    if result is not None:
        entry["result"] = _slim(result)
    if verification is not None:
        entry["verification"] = dict(verification)

    case.status = to
    case.updated_at = entry["at"]
    case.transitions.append(entry)
    return entry


def _slim(result: dict[str, Any]) -> dict[str, Any]:
    """执行结果只留可审计的字段，避免把整段 stdout 塞进 case.json。"""
    keep = ("id", "action_id", "approval_id", "action", "command", "exit_code", "dry_run",
            "ledger_result", "unknown_reason", "at", "approved_by", "error")
    out = {k: result.get(k) for k in keep if k in result}
    for key in ("stdout", "stderr"):
        val = result.get(key) or ""
        if isinstance(val, str) and val:
            out[key] = val[:1200]
    return out


def append_entry(
    case: TeamCase,
    frm: str,
    to: str,
    *,
    actor: str,
    action: str,
    detail: str = "",
    result: dict[str, Any] | None = None,
    verification: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """补记一条已发生的迁移（给编排器内部驱动的那几步用，不做合法性校验）。"""
    entry: dict[str, Any] = {
        "at": _now(),
        "from": frm,
        "to": to,
        "actor": actor or "系统",
        "action": action,
        "detail": detail,
    }
    if result is not None:
        entry["result"] = _slim(result)
    if verification is not None:
        entry["verification"] = dict(verification)
    case.transitions.append(entry)
    case.updated_at = entry["at"]
    return entry


def can(case: TeamCase, to: TeamStatus) -> bool:
    return to in ALLOWED.get(case.status, set())


def current_step(status: str) -> int:
    """给前端 stepper 用：闭环主干上的第几步（支线返回 -1）。"""
    order = ["awaiting_approval", "approved", "executing", "verifying", "closed"]
    return order.index(status) if status in order else -1
