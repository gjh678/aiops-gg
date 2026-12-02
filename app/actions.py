# -*- coding: utf-8 -*-
"""处置动作执行器（白名单 + 审计）。

设计原则：
1. **不接受任意命令**。只认预注册动作，参数按正则校验后套固定模板，
   从结构上杜绝 prompt 注入 → 任意命令执行（RCE）。
2. **默认演练**。``AIOPS_ALLOW_EXECUTE=1`` 才真执行；否则只返回将要执行的命令。
3. **全程留痕**。每次请求/审批/执行都写 ``ops/audit/actions.jsonl``。

动作分级：readonly 直接放行；medium/high 必须带 approved_by。
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

# 容器名白名单正则：不允许空格、分号、引号、$、反引号等一切 shell 元字符
CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")

# 动作目录：key 为动作名，value 为模板与风险等级
ACTIONS: dict[str, dict[str, Any]] = {
    "restart_container": {
        "template": "docker restart {container}",
        "risk": "medium",
        "label": "重启容器",
        "description": "重启指定容器；服务会短暂中断，需人工审批",
        "params": ["container"],
    },
    "start_container": {
        "template": "docker start {container}",
        "risk": "medium",
        "label": "启动容器",
        "description": "拉起已退出的容器；需人工审批",
        "params": ["container"],
    },
    "stop_container": {
        "template": "docker stop {container}",
        "risk": "high",
        "label": "停止容器",
        "description": "停止指定容器；会中断服务，需人工审批",
        "params": ["container"],
    },
    "inspect_container": {
        "template": "docker inspect --format '{{{{.State.Status}}}}' {container}",
        "risk": "readonly",
        "label": "查看容器状态",
        "description": "只读查询容器状态，无需审批",
        "params": ["container"],
    },
    # ---- 只读核查动作：供 /run-check 平台代跑，参数由解析器从命令里抠出来 ----
    "container_list": {
        "template": "docker ps -a",
        "risk": "readonly",
        "label": "列出容器",
        "description": "只读列出全部容器及状态，无需审批",
        "params": [],
    },
    "image_list": {
        "template": "docker images",
        "risk": "readonly",
        "label": "列出镜像",
        "description": "只读列出本机镜像，无需审批",
        "params": [],
    },
    "disk_free": {
        "template": "df -h",
        "risk": "readonly",
        "label": "查看磁盘",
        "description": "只读查看磁盘使用率，无需审批",
        "params": [],
    },
    "service_status": {
        "template": "systemctl status {service} --no-pager -l",
        "risk": "readonly",
        "label": "查看服务状态",
        "description": "只读查看 systemd 服务状态，无需审批",
        "params": ["service"],
    },
}

ROOT = Path(__file__).resolve().parents[1]
AUDIT_DIR = ROOT / "ops" / "audit"
AUDIT_FILE = AUDIT_DIR / "actions.jsonl"


class ActionError(ValueError):
    """动作或参数非法。"""


def catalog() -> list[dict[str, Any]]:
    return [
        {"action": k, "risk": v["risk"], "label": v["label"],
         "description": v["description"], "params": v["params"]}
        for k, v in ACTIONS.items()
    ]


def build_command(action: str, params: dict[str, Any]) -> tuple[str, str]:
    """校验并生成命令。返回 (command, risk)。不做任何字符串拼接以外的解释。"""
    spec = ACTIONS.get(action)
    if not spec:
        raise ActionError(f"未注册的动作：{action}（只允许 {', '.join(ACTIONS)}）")
    if not isinstance(params, dict):
        raise ActionError("params 必须是对象")
    missing = [p for p in spec["params"] if p not in params]
    if missing:
        raise ActionError(f"缺少参数：{', '.join(missing)}")
    # 每个声明的参数都按同一套白名单正则校验，杜绝 shell 元字符
    clean: dict[str, str] = {}
    for p in spec["params"]:
        val = str(params[p])
        if not CONTAINER_RE.fullmatch(val):
            raise ActionError(f"{p} 含非法字符（只允许字母数字 _ . - ，长度 1-63）")
        clean[p] = val
    if not clean:
        return spec["template"], spec["risk"]
    return spec["template"].format(**clean), spec["risk"]


def _audit(record: dict[str, Any]) -> None:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    with AUDIT_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _ssh_host() -> str:
    """只从环境变量取目标主机。

    不给默认值：环境变量没配时会静默连到一台写死的机器，
    既泄露基础设施信息，也让「没配置」伪装成「能跑」。
    """
    host = os.environ.get("AIOPS_SSH_HOST", "").strip()
    if not host:
        raise ActionError("未配置 AIOPS_SSH_HOST：拒绝连接到未声明的默认主机")
    return host


def execution_allowed() -> bool:
    """执行器底层开关：必须与值班台显示的一致。

    只看 os.environ 会让「按钮开了、平台照样 dry-run」——这正是
    v0.3.2 引入运行时覆盖后最容易踩的坑：判断口径必须唯一。
    """
    from app.switches import effective_switches

    return effective_switches().allow_execute


def ensure_executable() -> None:
    """真执行前的环境校验；演练模式（未开执行开关）直接放行。

    在状态机迁移到「执行中」之前调用：缺配置应该在拒绝阶段暴露，
    而不是把工单推到 executing 再报错。
    """
    if not execution_allowed():
        return
    _ssh_host()


def execute(
    action: str,
    params: dict[str, Any],
    *,
    case_id: str = "",
    approved_by: str = "",
    note: str = "",
    force_dry_run: bool = False,
    ledger_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """执行一个白名单动作；写操作未开启执行开关时只做演练。

    只读动作（risk=readonly）不受演练开关限制：它不改变任何状态，
    演练模式下也照常真执行——这正是"平台代跑核查"的意义。
    """
    command, risk = build_command(action, params)
    allow = execution_allowed()
    dry_run = force_dry_run or ((risk != "readonly") and not allow)
    if risk != "readonly" and not dry_run and not approved_by:
        raise ActionError("写操作必须提供 approved_by（审批人）")

    record: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12],
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "case_id": case_id,
        "action": action,
        "params": params,
        "command": command,
        "risk": risk,
        "approved_by": approved_by,
        "note": note,
        "dry_run": dry_run,
        "exit_code": None,
        "stdout": "",
        "stderr": "",
        "elapsed_ms": 0,
    }

    if dry_run:
        record["stdout"] = "[演练模式] 未真正执行。请在值班台「控制状态」开启「自动处置」后重试。"
        _audit(record)
        return record

    # 真执行前先确认目标主机已配置：缺配置应当失败，而不是回落默认地址
    host = _ssh_host()
    ledger_action_id = ""
    if ledger_context and risk != "readonly":
        from app import action_ledger

        prepared = action_ledger.prepare(command=command, action=action, **ledger_context)
        ledger_action_id = prepared["action_id"]
        record["action_id"] = ledger_action_id
        record["approval_id"] = prepared["approval_id"]
    started = datetime.now()
    result_unknown = False
    unknown_reason = ""
    try:
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", host, command],
            capture_output=True, text=True, timeout=30,
        )
        record["exit_code"] = proc.returncode
        record["stdout"] = (proc.stdout or "").strip()[:4000]
        record["stderr"] = (proc.stderr or "").strip()[:4000]
    except subprocess.TimeoutExpired:
        record["exit_code"] = -1
        record["stderr"] = "SSH 执行超时（30s）"
        result_unknown = True
        unknown_reason = record["stderr"]
    except Exception as exc:  # noqa: BLE001
        record["exit_code"] = -1
        record["stderr"] = f"执行失败：{exc}"
        result_unknown = True
        unknown_reason = record["stderr"]
    record["elapsed_ms"] = int((datetime.now() - started).total_seconds() * 1000)
    _audit(record)
    if ledger_action_id:
        from app import action_ledger

        ledger_result = "unknown" if result_unknown else ("success" if record["exit_code"] == 0 else "failed")
        action_ledger.complete(
            ledger_action_id,
            receipt={k: record.get(k) for k in ("id", "at", "exit_code", "stdout", "stderr", "elapsed_ms")},
            result=ledger_result,
            unknown_reason=unknown_reason,
        )
        record["ledger_result"] = ledger_result
        if unknown_reason:
            record["unknown_reason"] = unknown_reason
    return record


def recent(limit: int = 50) -> list[dict[str, Any]]:
    if not AUDIT_FILE.is_file():
        return []
    lines = AUDIT_FILE.read_text(encoding="utf-8").splitlines()[-limit:]
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return list(reversed(out))
