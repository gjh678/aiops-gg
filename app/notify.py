# -*- coding: utf-8 -*-
"""W5 · 通知适配器（飞书 / 企业微信 / mock）。

设计：
- 统一 `AlertNotification`，渠道只负责「怎么发」；
- 每次发送都写 `ops/state/notify.jsonl`（渠道、时间、成功/失败、错误），
  答辩时可以证明「有送达记录」，而不是只有一行代码；
- 没有配置 webhook 时自动降级为 mock，不对外发消息。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from typing import Any

import httpx

from app.config import get_settings

CHANNELS = ("mock", "feishu", "wecom")


def feishu_sign(secret: str, timestamp: str) -> str:
    """飞书自定义机器人签名：base64(hmac_sha256(key=f"{ts}\\n{secret}", msg=b""))。"""
    key = f"{timestamp}\n{secret}".encode("utf-8")
    digest = hmac.new(key, b"", digestmod=hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def build_payload(channel: str, text: str, *, secret: str = "", ts: str = "") -> dict[str, Any]:
    if channel == "feishu":
        payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
        if secret:
            payload["timestamp"] = ts
            payload["sign"] = feishu_sign(secret, ts)
        return payload
    if channel == "wecom":
        return {"msgtype": "text", "text": {"content": text}}
    return {"text": text}


def _log(record: dict[str, Any]) -> None:
    path = Path(get_settings().notify_log_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")


def recent(limit: int = 20) -> list[dict[str, Any]]:
    path = Path(get_settings().notify_log_path)
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    out = []
    for ln in lines:
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return list(reversed(out))


async def send(channel: str, text: str, *, alert_id: str = "") -> dict[str, Any]:
    if channel not in CHANNELS:
        raise ValueError(f"未知渠道：{channel}")
    s = get_settings()
    url = {"feishu": s.feishu_webhook, "wecom": s.wecom_webhook}.get(channel, "")
    record: dict[str, Any] = {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "channel": channel,
        "alert_id": alert_id, "ok": False, "status": 0, "error": "",
    }
    if channel == "mock" or not url:
        record.update(ok=True, status=0, error="" if channel == "mock" else "未配置 webhook，降级 mock")
        _log(record)
        return record
    ts = str(int(time.time()))
    payload = build_payload(channel, text, secret=s.feishu_secret if channel == "feishu" else "", ts=ts)
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.post(url, json=payload)
        record["status"] = r.status_code
        record["ok"] = 200 <= r.status_code < 300
        if not record["ok"]:
            record["error"] = r.text[:200]
    except Exception as exc:  # noqa: BLE001
        record["error"] = f"{type(exc).__name__}: {exc}"
    _log(record)
    return record
