# -*- coding: utf-8 -*-
"""只读核查命令解析器。

诊断岗给出的命令经常带管道（如 ``docker images | grep -i demo-unreachable``）。
平台**绝不把模型输出直接交给 shell**——这里把命令解析成
「预注册动作 + 白名单参数 + 平台侧过滤」，三样都认不出来就返回 None，
前端按"人工处理 + 复制命令"兜底。

白名单原则：宁可少认，不可认错。多级管道、awk/sed、重定向一律不认。
"""

from __future__ import annotations

import re
from typing import Any

# 与 actions.CONTAINER_RE 同一套字符集：字母数字开头，仅 _ . - ，长度 1-63
_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}"

# 命令头 → 动作名。只认下面这几种，参数从捕获组里来。
_HEAD_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(rf"^\s*docker\s+images\s*$"), "image_list"),
    (re.compile(r"^\s*docker\s+ps\s+(-a\s*)?$"), "container_list"),
    (re.compile(r"^\s*docker\s+ps\s*$"), "container_list"),
    (re.compile(rf"^\s*docker\s+inspect\s+({_NAME})\s*$"), "inspect_container"),
    (re.compile(r"^\s*df\s+-h\s*$"), "disk_free"),
    (re.compile(rf"^\s*systemctl\s+status\s+({_NAME})\s*$"), "service_status"),
)

# 管道尾巴只认 grep，且只认 -i 这一个 flag，关键词必须是无引号裸词
_GREP_TAIL = re.compile(r"^\s*grep\s+(?:(-i)\s+)?([A-Za-z0-9_.:\-/]+)\s*$")


def parse_readonly(command: str) -> dict[str, Any] | None:
    """把一条只读命令解析成平台动作。

    返回 ``{"action": str, "params": dict, "grep": str, "readonly": True}``；
    不是白名单只读命令就返回 None（调用方按人工处理兜底）。
    """
    raw = (command or "").strip()
    if not raw or raw.count("|") > 1 or any(c in raw for c in ";>&`$\\"):
        return None

    head, grep_kw = raw, ""
    if "|" in raw:
        head, tail = (part.strip() for part in raw.split("|", 1))
        m = _GREP_TAIL.match(tail)
        if not m:
            return None
        grep_kw = m.group(2)

    head = re.sub(r"\s+", " ", head)
    for pat, action in _HEAD_PATTERNS:
        m = pat.match(head)
        if not m:
            continue
        params: dict[str, str] = {}
        if action in {"inspect_container", "service_status"}:
            params = {"container" if action == "inspect_container" else "service": m.group(1)}
        return {"action": action, "params": params, "grep": grep_kw, "readonly": True}
    return None


def filter_lines(stdout: str, keyword: str) -> str:
    """平台侧代替 `| grep`：按行过滤，大小写不敏感。"""
    if not keyword:
        return stdout
    lines = [ln for ln in stdout.splitlines() if ln.strip()]
    if not lines:
        return ""
    kw = keyword.lower()
    kept = [ln for ln in lines if kw in ln.lower()]
    # 一行都没匹配上时给出明确提示，而不是空白
    return "\n".join(kept) if kept else f"(无匹配行：关键词 {keyword})"


# 白名单写操作的唯一形态：docker restart|start|stop <容器名>
_WRITE_RE = re.compile(r"^\s*docker\s+(restart|start|stop)\s+([A-Za-z0-9][A-Za-z0-9_.-]{0,62})\s*$")


def pick_write_step(steps: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """从处置方案的全部步骤里找**第一个**白名单写操作。

    为什么不能只看 steps[0]：真实方案常是「S1 核查 + S2 修复」，
    只看第一步会把真正的修复动作漏掉，页面就永远没有可执行按钮。
    返回 {"index": i, "id": ..., "command": ..., "action": ..., "container": ...}，没有则 None。
    """
    for i, step in enumerate(steps or []):
        command = str((step or {}).get("command", "")).strip()
        m = _WRITE_RE.match(command)
        if not m:
            continue
        return {
            "index": i,
            "id": (step or {}).get("id") or f"S{i + 1}",
            "command": command,
            "verb": m.group(1),
            "container": m.group(2),
        }
    return None


def pick_check_step(steps: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    """从处置方案的全部步骤里找第一个可代跑的只读核查步骤（含解析结果）。"""
    for i, step in enumerate(steps or []):
        command = str((step or {}).get("command", "")).strip()
        parsed = parse_readonly(command)
        if parsed:
            return {"index": i, "id": (step or {}).get("id") or f"S{i + 1}",
                    "command": command, **parsed}
    return None


def fix_step_command(steps: list[dict[str, Any]] | None) -> str:
    """兜底用：没有白名单写操作时，取**最后一步**的命令作为人工处置命令。

    处置岗的习惯是「先查后修」，最后一步通常是真正的修复动作；
    全空时返回空串。
    """
    for step in reversed(steps or []):
        command = str((step or {}).get("command", "")).strip()
        if command:
            return command
    return ""


def describe(action: str) -> str:
    """给前端展示用的一句话说明。"""
    return {
        "image_list": "列出本机镜像",
        "container_list": "列出全部容器",
        "inspect_container": "查看容器状态",
        "disk_free": "查看磁盘使用率",
        "service_status": "查看服务状态",
    }.get(action, action)
