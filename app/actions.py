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
    container = str(params["container"])
    if not CONTAINER_RE.fullmatch(container):
        raise ActionError("container 含非法字符（只允许字母数字 _ . - ，长度 1-63）")
    return spec["template"].format(container=container), spec["risk"]


def _audit(record: dict[str, Any]) -> None:
    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    with AUDIT_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def _ssh_host() -> str:
    return os.environ.get("AIOPS_SSH_HOST", "root@47.99.2.222")


def execute(
    action: str,
    params: dict[str, Any],
    *,
    case_id: str = "",
    approved_by: str = "",
    note: str = "",
) -> dict[str, Any]:
    """执行一个白名单动作；未开启执行开关时只做演练。"""
    command, risk = build_command(action, params)
    allow = os.environ.get("AIOPS_ALLOW_EXECUTE", "0") == "1"
    dry_run = not allow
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
        record["stdout"] = "[演练模式] 未真正执行。设置 AIOPS_ALLOW_EXECUTE=1 后生效。"
        _audit(record)
        return record

    started = datetime.now()
    try:
        proc = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", _ssh_host(), command],
            capture_output=True, text=True, timeout=30,
        )
        record["exit_code"] = proc.returncode
        record["stdout"] = (proc.stdout or "").strip()[:4000]
        record["stderr"] = (proc.stderr or "").strip()[:4000]
    except subprocess.TimeoutExpired:
        record["exit_code"] = -1
        record["stderr"] = "SSH 执行超时（30s）"
    except Exception as exc:  # noqa: BLE001
        record["exit_code"] = -1
        record["stderr"] = f"执行失败：{exc}"
    record["elapsed_ms"] = int((datetime.now() - started).total_seconds() * 1000)
    _audit(record)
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
