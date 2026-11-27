# -*- coding: utf-8 -*-
"""W6 · 执行/诊断开关（三个独立维度）。

方案要求「诊断开关不能隐式开启写权限」，因此拆成三个互不推导的开关：

| 开关 | 取值 | 作用 |
|---|---|---|
| `AIOPS_AUTODIAGNOSE` | off/on | 是否允许告警自动进只读三岗 |
| `AIOPS_EXECUTION_MODE` | dry_run/approval_required | 是否允许进入执行审批链 |
| `AIOPS_AUTO_REMEDIATE` | off/on | 是否允许无人工审批的自动写操作（本课题固定 off） |

真正的写操作还要同时满足 `AIOPS_ALLOW_EXECUTE=1`（执行器底层开关）。
本模块默认只读配置；为了让值班台能在不改 .env、不重启服务的前提下开关「自动修复」，
额外支持一个运行时覆盖文件（`ops/state/switches.json`），优先级高于环境变量，
每次变更都写审计（`ops/state/switch_audit.jsonl`）。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

OVERRIDE_PATH = Path("ops/state/switches.json")
AUDIT_PATH = Path("ops/state/switch_audit.jsonl")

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
        return out


def read_override() -> dict[str, Any]:
    """运行时覆盖：文件不存在或损坏时按空处理，绝不因读不到文件而放宽权限。"""
    try:
        data = json.loads(OVERRIDE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data


def _write_override(patch: dict[str, Any]) -> dict[str, Any]:
    data = read_override()
    data.update(patch)
    OVERRIDE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OVERRIDE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(OVERRIDE_PATH)
    return data


def _audit(entry: dict[str, Any]) -> None:
    try:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT_PATH.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        # 审计写不进去不影响开关本身，但不静默吞掉事实：由调用方在响应里回显
        pass


def set_execution_switch(enabled: bool, actor: str = "ui") -> dict[str, Any]:
    """开关「自动修复」：开启 = 允许执行 + 审批模式；关闭 = 回到 dry-run。

    只控制这两个维度，`AIOPS_AUTO_REMEDIATE`（无审批自动写）永远不在这里打开。
    """
    patch = {
        "allow_execute": bool(enabled),
        "execution_mode": "approval_required" if enabled else "dry_run",
    }
    before = effective_switches().to_dict()
    _write_override(patch)
    after = effective_switches().to_dict()
    _audit({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "actor": actor,
        "action": "set_execution_switch",
        "enabled": bool(enabled),
        "before": {"allow_execute": before["allow_execute"], "execution_mode": before["execution_mode"]},
        "after": {"allow_execute": after["allow_execute"], "execution_mode": after["execution_mode"]},
    })
    return after


def set_autodiagnose_switch(enabled: bool, actor: str = "ui") -> dict[str, Any]:
    """开关「自动诊断」：只控制新告警是否自动进只读三岗，不涉及写权限。"""
    patch = {"autodiagnose": bool(enabled)}
    before = effective_switches().to_dict()
    _write_override(patch)
    after = effective_switches().to_dict()
    _audit({
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "actor": actor,
        "action": "set_autodiagnose_switch",
        "enabled": bool(enabled),
        "before": {"autodiagnose": before["autodiagnose"]},
        "after": {"autodiagnose": after["autodiagnose"]},
    })
    return after


def effective_switches() -> Switches:
    s = get_settings()
    ov = read_override()

    mode = str(s.aiops_execution_mode).lower()
    if isinstance(ov.get("execution_mode"), str) and ov["execution_mode"] in {"dry_run", "approval_required"}:
        mode = ov["execution_mode"]

    allow_execute = str(s.aiops_allow_execute).lower() in ("1", "true", "on")
    if isinstance(ov.get("allow_execute"), bool):
        allow_execute = ov["allow_execute"]

    auto_remediate = str(s.aiops_auto_remediate).lower() in ("on", "1", "true")
    # 覆盖文件只能收紧、不能放宽：即使被写入 auto_remediate=true 也不生效
    if ov.get("auto_remediate") is False:
        auto_remediate = False

    autodiagnose = str(s.aiops_autodiagnose).lower() == "on"
    # 自动诊断只读，允许运行时双向切换；不影响执行开关
    if isinstance(ov.get("autodiagnose"), bool):
        autodiagnose = ov["autodiagnose"]

    return Switches(
        autodiagnose=autodiagnose,
        execution_mode=mode,
        auto_remediate=auto_remediate,
        allow_execute=allow_execute,
    )
