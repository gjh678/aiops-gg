# -*- coding: utf-8 -*-
"""告警接收与推送。

链路：Prometheus 规则 → Alertmanager → `POST /api/alerts/webhook` → 落盘 + 飞书群。

设计取舍：
- 推送**不经过 agent**（7×24 的管道不该烧 token）；agent 只在人点「诊断」时才醒。
- 飞书 webhook 从环境变量 ``FEISHU_WEBHOOK`` 读；未配置则只落盘不推送。
"""

from __future__ import annotations

import json
import os
import time
import urllib.request
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.notify import feishu_sign

STATE_OPEN = "open"
STATE_INVESTIGATING = "investigating"
STATE_RESOLVED = "resolved"
STATE_IGNORED = "ignored"

ROOT = Path(__file__).resolve().parents[1]
ALERT_DIR = ROOT / "ops" / "alerts"
ALERT_FILE = ALERT_DIR / "alerts.jsonl"


def normalize(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """把 Alertmanager 的 webhook 载荷压成扁平告警列表。"""
    out: list[dict[str, Any]] = []
    for a in payload.get("alerts", []) or []:
        labels = a.get("labels") or {}
        ann = a.get("annotations") or {}
        out.append({
            "id": uuid.uuid4().hex[:10],
            "received_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": a.get("status", "firing"),
            # 处理状态与工单是两条线，靠 state / case_id 串起来
            "state": "resolved" if a.get("status") == "resolved" else STATE_OPEN,
            "case_id": "",
            "alertname": labels.get("alertname", "unknown"),
            "severity": labels.get("severity", "warning"),
            "instance": labels.get("instance", ""),
            "service": labels.get("service", ""),
            "labels": {str(k): str(v) for k, v in labels.items()},
            "summary": ann.get("summary", ""),
            "description": ann.get("description", ""),
            "starts_at": a.get("startsAt", ""),
            "fingerprint": a.get("fingerprint", ""),
            "group_key": "|".join(
                [labels.get("alertname", ""), labels.get("service", ""), labels.get("env", "")]
            ).strip("|"),
            "source": payload.get("receiver", "alertmanager"),
            "data_class": payload.get("data_class", "unverified_webhook"),
        })
    return out


def save(items: list[dict[str, Any]]) -> None:
    ALERT_DIR.mkdir(parents=True, exist_ok=True)
    with ALERT_FILE.open("a", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")


def recent(limit: int = 50) -> list[dict[str, Any]]:
    if not ALERT_FILE.is_file():
        return []
    lines = ALERT_FILE.read_text(encoding="utf-8").splitlines()[-limit:]
    out: list[dict[str, Any]] = []
    for line in lines:
        try:
            item = json.loads(line)
            item["silenced"] = _is_silenced(item)
            out.append(item)
        except json.JSONDecodeError:
            continue
    return list(reversed(out))


def push_feishu(text: str) -> dict[str, Any]:
    """推送到飞书群机器人。未配置 webhook 时返回 skipped。"""
    settings = get_settings()
    url = (settings.feishu_webhook or os.environ.get("FEISHU_WEBHOOK", "")).strip()
    if not url:
        return {"ok": False, "skipped": True, "reason": "未配置 FEISHU_WEBHOOK"}
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
    secret = (settings.feishu_secret or "").strip()
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = feishu_sign(secret, ts)
    body = json.dumps(payload, ensure_ascii=False).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode())
            return {"ok": data.get("code", data.get("StatusCode", -1)) == 0, "status": r.status}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


def push_wecom(text: str) -> dict[str, Any]:
    """推送到企业微信群机器人（只负责通知，不参与对话）。"""
    url = (get_settings().wecom_webhook or os.environ.get("WECOM_WEBHOOK", "")).strip()
    if not url:
        return {"ok": False, "skipped": True, "reason": "未配置 WECOM_WEBHOOK"}
    body = json.dumps(
        {"msgtype": "text", "text": {"content": text}},
        ensure_ascii=False,
    ).encode()
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.loads(r.read().decode())
            return {"ok": data.get("errcode", data.get("code", -1)) == 0, "status": r.status}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": type(exc).__name__}


def format_alert_text(a: dict[str, Any]) -> str:
    icon = "🔴" if a.get("severity") == "critical" else "🟠"
    lines = [
        f"{icon} {a.get('alertname')} · {a.get('severity')}",
        f"实例：{a.get('instance') or '-'}",
        f"摘要：{a.get('summary') or '-'}",
    ]
    if a.get("description"):
        lines.append(f"详情：{a['description']}")
    lines.append(f"时间：{a.get('received_at')}")
    return "\n".join(lines)


def load_all() -> list[dict[str, Any]]:
    """整表读取（告警量很小，重写比追加更适合改状态）。"""
    if not ALERT_FILE.is_file():
        return []
    out: list[dict[str, Any]] = []
    for line in ALERT_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def _normalize_status(item: dict[str, Any]) -> dict[str, Any]:
    """把 status 对齐到 state。

    state 是「处理状态」，status 是「告警状态」。之前 resolve_for_case / ack 只改
    state，导致出现 status=firing 但 state=resolved 的记录——任何按 status 筛选的
    逻辑都会把已恢复的告警当成活动告警。
    """
    if item.get("state") in (STATE_RESOLVED, STATE_IGNORED):
        item["status"] = "resolved"
    elif item.get("state") in (STATE_OPEN, STATE_INVESTIGATING):
        item["status"] = "firing"
    return item


def _collapse_live(items: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """同一 fingerprint 的多条「活动」记录合并成一条。

    保留较新的那条，把旧记录的 repeats / case_id / first_seen 合并过去。
    resolved / ignored 的历史记录不动（审计需要）。
    """
    live: dict[str, int] = {}
    drop: set[int] = set()
    for idx, item in enumerate(items):
        fp = item.get("fingerprint") or ""
        if not fp or item.get("state") not in (STATE_OPEN, STATE_INVESTIGATING):
            continue
        prev = live.get(fp)
        if prev is None:
            live[fp] = idx
            continue
        newer, older = (
            (idx, prev)
            if (items[idx].get("received_at") or "") >= (items[prev].get("received_at") or "")
            else (prev, idx)
        )
        items[newer]["repeats"] = int(items[newer].get("repeats") or 1) + int(items[older].get("repeats") or 1)
        if not items[newer].get("case_id") and items[older].get("case_id"):
            items[newer]["case_id"] = items[older]["case_id"]
        firsts = [x for x in (items[newer].get("first_seen"), items[older].get("first_seen")) if x]
        if firsts:
            items[newer]["first_seen"] = min(firsts)
        drop.add(older)
        live[fp] = newer
    return [a for i, a in enumerate(items) if i not in drop], len(drop)


def compact() -> dict[str, int]:
    """一次性清理：合并重复的活动告警 + 修正 status/state 不一致。"""
    original = load_all()
    items, dropped = _collapse_live(original)
    _rewrite(items)
    return {"before": len(original), "after": len(items), "dropped": dropped}


def _rewrite(items: list[dict[str, Any]]) -> None:
    ALERT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = ALERT_FILE.with_suffix(".jsonl.tmp")
    tmp.write_text(
        "\n".join(json.dumps(_normalize_status(i), ensure_ascii=False) for i in items) + "\n",
        encoding="utf-8",
    )
    tmp.replace(ALERT_FILE)


def _patch(pred, fields: dict[str, Any]) -> int:
    items = load_all()
    hit = 0
    for it in items:
        if pred(it):
            it.update(fields)
            hit += 1
    if hit:
        _rewrite(items)
    return hit


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _is_silenced(item: dict[str, Any], at: datetime | None = None) -> bool:
    until = str(item.get("silenced_until") or "")
    if not until:
        return False
    try:
        deadline = datetime.fromisoformat(until)
    except ValueError:
        return False
    now = at or datetime.now().astimezone()
    if deadline.tzinfo is None:
        deadline = deadline.astimezone()
    return deadline > now


def silence(alert_id: str, actor: str, reason: str, duration_minutes: int = 60) -> int:
    """临时静默告警；静默不等于关单，保留告警和操作记录。"""
    if not alert_id:
        return 0
    minutes = max(1, min(int(duration_minutes), 24 * 60))
    until = (datetime.now().astimezone() + timedelta(minutes=minutes)).isoformat(timespec="seconds")
    return _patch(
        lambda a: a.get("id") == alert_id and a.get("state") not in (STATE_RESOLVED, STATE_IGNORED),
        {
            "silenced_until": until,
            "silenced_by": actor,
            "silenced_reason": reason or "临时静默",
        },
    )


def unsilence(alert_id: str) -> int:
    if not alert_id:
        return 0
    return _patch(
        lambda a: a.get("id") == alert_id,
        {"silenced_until": "", "silenced_by": "", "silenced_reason": ""},
    )


def link_case(alert_id: str, case_id: str) -> int:
    """从告警发起诊断：告警进入「处理中」。

    已 resolved / ignored 的告警不能被迟到的工单翻回处理中；
    否则会出现「业务已恢复、告警还挂在 investigating」的假活动告警。
    """
    if not alert_id:
        return 0
    items = load_all()
    hit = 0
    for item in items:
        if item.get("id") != alert_id:
            continue
        if item.get("state") not in (STATE_OPEN, STATE_INVESTIGATING):
            continue
        item.update({"state": STATE_INVESTIGATING, "case_id": case_id, "linked_at": _now()})
        hit += 1
    if hit:
        _rewrite(items)
    return hit


def resolve_for_case(case_id: str, actor: str = "", reason: str = "") -> int:
    """工单关单后，把关联告警标记为已处置。"""
    if not case_id:
        return 0
    return _patch(
        lambda a: a.get("case_id") == case_id and a.get("state") != STATE_RESOLVED,
        {
            "state": STATE_RESOLVED,
            "resolved_at": _now(),
            "resolved_by": actor or "系统",
            "resolution": reason or "关联工单已关单",
        },
    )


def ack(alert_id: str, actor: str, reason: str) -> int:
    """人工忽略：没有工单也能消警，但要留人和理由。"""
    return _patch(
        lambda a: a.get("id") == alert_id,
        {
            "state": STATE_IGNORED,
            "resolved_at": _now(),
            "resolved_by": actor,
            "resolution": reason or "人工忽略",
        },
    )


def stats(items: list[dict[str, Any]] | None = None) -> dict[str, int]:
    data = load_all() if items is None else items
    out = {STATE_OPEN: 0, STATE_INVESTIGATING: 0, STATE_RESOLVED: 0, STATE_IGNORED: 0}
    out["silenced"] = 0
    for a in data:
        st = a.get("state") or (STATE_RESOLVED if a.get("status") == "resolved" else STATE_OPEN)
        out[st] = out.get(st, 0) + 1
        if _is_silenced(a) and st in (STATE_OPEN, STATE_INVESTIGATING):
            out["silenced"] += 1
    out["total"] = len(data)
    return out


def resolve_by_fingerprint(
    fingerprint: str,
    note: str = "Alertmanager 已恢复",
    *,
    resolved_by: str = "alertmanager",
) -> int:
    """收到 resolved 事件时，按 fingerprint 把之前的 firing 记录收掉。

    resolved_by 必须如实传：业务探针自己恢复的告警不能记成 Alertmanager 收的。
    """
    if not fingerprint:
        return 0
    return _patch(
        lambda a: a.get("fingerprint") == fingerprint and a.get("state") != STATE_RESOLVED,
        {"state": STATE_RESOLVED, "status": "resolved",
         "resolved_at": _now(), "resolved_by": resolved_by, "resolution": note},
    )


def upsert(items: list[dict[str, Any]]) -> dict[str, int]:
    """按 fingerprint 去重写入。

    - 同 fingerprint 且尚未结束的记录：只刷新 received_at / last_seen / repeats，不新增；
    - resolved 事件：不落新行，交给 resolve_by_fingerprint 回收已有记录；
    - 其余按新告警追加。
    """
    existing = load_all()
    existing, collapsed = _collapse_live(existing)
    live = {
        a.get("fingerprint"): a
        for a in existing
        if a.get("fingerprint") and a.get("state") in (STATE_OPEN, STATE_INVESTIGATING)
    }
    added = updated = skipped = 0
    for it in items:
        fp = it.get("fingerprint") or ""
        if it.get("status") == "resolved":
            skipped += 1
            continue
        cur = live.get(fp) if fp else None
        if cur is not None:
            cur["received_at"] = it.get("received_at", cur.get("received_at"))
            cur["last_seen"] = it.get("received_at", cur.get("last_seen"))
            cur["repeats"] = int(cur.get("repeats") or 1) + 1
            # 摘要/描述可能被上游更新，跟着刷
            for k in ("summary", "description", "severity", "service", "instance"):
                if it.get(k):
                    cur[k] = it[k]
            updated += 1
        else:
            it["repeats"] = 1
            it["first_seen"] = it.get("received_at")
            existing.append(it)
            added += 1
    if added or updated or collapsed:
        _rewrite(existing)
    return {"added": added, "updated": updated, "skipped_resolved": skipped, "collapsed": collapsed}
