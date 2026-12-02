# -*- coding: utf-8 -*-
"""动作账本（r9）：执行前持久化审批绑定，执行后记录回执，中断可对账。

与 ops/audit/actions.jsonl 的基础执行审计并存：
- actions.jsonl 记录每次请求/演练/执行的原始结果；
- action_ledger.jsonl 是 append-only 事件账本，先 prepared 后 completed/unknown，
  保证「动作已发出但平台中断」时仍能按 action_id 找回审批目标与命令摘要。
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.config import get_settings

ROOT = Path(__file__).resolve().parents[1]


def _path() -> Path:
    p = Path(get_settings().action_ledger_path)
    return p if p.is_absolute() else ROOT / p


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _append(event: dict[str, Any]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def command_hash(command: str) -> str:
    return hashlib.sha256(command.encode("utf-8")).hexdigest()


def new_approval(actor: str, note: str = "") -> dict[str, Any]:
    """生成带 approval_id 与有效期的审批记录，供执行前绑定。"""
    now = datetime.now(timezone.utc)
    ttl = get_settings().approval_ttl_s
    return {
        "approved": True,
        "approved_by": actor,
        "at": now.astimezone().isoformat(timespec="seconds"),
        "note": note,
        "approval_id": uuid.uuid4().hex[:12],
        "expires_at": (now + timedelta(seconds=ttl)).astimezone().isoformat(timespec="seconds"),
    }


def approval_expired(approval: dict[str, Any]) -> bool:
    raw = str(approval.get("expires_at") or "")
    if not raw:
        return False
    try:
        expires = datetime.fromisoformat(raw)
    except ValueError:
        return True
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) >= expires


def prepare(
    *,
    case_id: str,
    asset_id: str,
    environment: str,
    target_id: str,
    action: str,
    command: str,
    approval: dict[str, Any],
) -> dict[str, Any]:
    """真实写动作发出前持久化 action_id 与审批绑定。"""
    event = {
        "event": "prepared",
        "action_id": uuid.uuid4().hex[:12],
        "case_id": case_id,
        "asset_id": asset_id,
        "environment": environment,
        "target_id": target_id,
        "action": action,
        "command": command,
        "command_hash": command_hash(command),
        "approval_id": str(approval.get("approval_id") or ""),
        "approved_by": str(approval.get("approved_by") or ""),
        "approved_at": str(approval.get("at") or ""),
        "expires_at": str(approval.get("expires_at") or ""),
        "result": "pending",
        "unknown_reason": "",
        "at": _now(),
    }
    _append(event)
    return event


def complete(
    action_id: str,
    *,
    receipt: dict[str, Any],
    result: str,
    unknown_reason: str = "",
) -> dict[str, Any]:
    """得到回执后记录结果；没有可靠回执时标记 unknown，不自动重试。"""
    event = {
        "event": "unknown" if result == "unknown" else "completed",
        "action_id": action_id,
        "execution_receipt": receipt,
        "result": result,
        "unknown_reason": unknown_reason,
        "at": _now(),
    }
    _append(event)
    return event


def _read_events() -> list[dict[str, Any]]:
    path = _path()
    if not path.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _merge(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    states: dict[str, dict[str, Any]] = {}
    for ev in events:
        aid = str(ev.get("action_id") or "")
        if not aid:
            continue
        states.setdefault(aid, {}).update(ev)
    return states


def latest(action_id: str) -> dict[str, Any] | None:
    return _merge(_read_events()).get(action_id)


def list_actions(limit: int = 50, case_id: str = "") -> list[dict[str, Any]]:
    items = list(_merge(_read_events()).values())
    if case_id:
        items = [s for s in items if s.get("case_id") == case_id]
    items.sort(key=lambda s: str(s.get("at") or ""), reverse=True)
    return items[:limit]


def has_unknown(case_id: str) -> bool:
    return any(s.get("result") == "unknown" for s in list_actions(limit=1000, case_id=case_id))


def reconcile_on_startup() -> list[dict[str, Any]]:
    """找出 prepared 但没有回执的动作，标记 unknown，等待人工对账。"""
    unknown: list[dict[str, Any]] = []
    for aid, state in _merge(_read_events()).items():
        if state.get("event") == "prepared" and state.get("result") == "pending":
            ev = complete(aid, receipt={}, result="unknown", unknown_reason="interrupted_before_receipt")
            unknown.append({**state, **ev})
    return unknown