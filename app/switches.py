# -*- coding: utf-8 -*-
"""W6 · 执行/诊断开关（三个独立维度）。

方案要求「诊断开关不能隐式开启写权限」，因此拆成三个互不推导的开关：

| 开关 | 取值 | 作用 |
|---|---|---|
| `AIOPS_AUTODIAGNOSE` | off/on | 是否允许告警自动进只读三岗 |
| `AIOPS_EXECUTION_MODE` | dry_run/approval_required | 是否允许进入执行审批链 |
| `AIOPS_AUTO_REMEDIATE` | off/on | 是否允许无人工审批的自动写操作（本课题固定 off） |

真正的写操作还要同时满足 `AIOPS_ALLOW_EXECUTE=1`（执行器底层开关）。
本模块只做「读配置 + 给结论」，不改变任何运行时状态。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config import get_settings


@dataclass(frozen=True)
class Switches:
    autodiagnose: bool
    execution_mode: str
    auto_remediate: bool
    allow_execute: bool

    @property
    def can_execute(self) -> bool:
        """进入执行审批链：必须显式 approval_required，且自动修复必须关闭。"""
        return (
            self.execution_mode == "approval_required"
            and self.allow_execute
            and not self.auto_remediate
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "autodiagnose": self.autodiagnose,
            "execution_mode": self.execution_mode,
            "auto_remediate": self.auto_remediate,
            "allow_execute": self.allow_execute,
            "can_execute": self.can_execute,
            "warnings": self.warnings(),
        }

    def warnings(self) -> list[str]:
        out: list[str] = []
        if self.auto_remediate:
            out.append("AIOPS_AUTO_REMEDIATE=on：允许无人工审批的自动写操作，违反课程安全基线")
        if self.execution_mode == "approval_required" and self.allow_execute:
            out.append("当前允许真实执行：审批通过后会真正执行白名单命令")
        if self.execution_mode == "dry_run":
            out.append("当前为演练模式：批准后只生成执行记录，不会真正执行")
        return out


def effective_switches() -> Switches:
    s = get_settings()
    return Switches(
        autodiagnose=str(s.aiops_autodiagnose).lower() == "on",
        execution_mode=str(s.aiops_execution_mode).lower(),
        auto_remediate=str(s.aiops_auto_remediate).lower() in ("on", "1", "true"),
        allow_execute=str(s.aiops_allow_execute).lower() in ("1", "true", "on"),
    )
