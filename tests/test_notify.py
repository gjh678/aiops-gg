# -*- coding: utf-8 -*-
"""W5 通知：签名确定性、mock 落日志、未知渠道拒绝。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from app import notify


def test_feishu_sign_matches_reference():
    secret, ts = "s3cr3t", "1700000000"
    expect = base64.b64encode(hmac.new(f"{ts}\n{secret}".encode(), b"", hashlib.sha256).digest()).decode()
    assert notify.feishu_sign(secret, ts) == expect


def test_build_payload_shapes():
    assert notify.build_payload("wecom", "hi")["msgtype"] == "text"
    p = notify.build_payload("feishu", "hi", secret="s", ts="1")
    assert p["sign"] and p["timestamp"] == "1"
    assert notify.build_payload("mock", "hi")["text"] == "hi"


async def test_mock_send_writes_log(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTIFY_LOG_PATH", str(tmp_path / "n.jsonl"))
    from app.config import get_settings
    get_settings.cache_clear()
    r = await notify.send("mock", "hello", alert_id="a1")
    assert r["ok"] is True
    lines = (tmp_path / "n.jsonl").read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[-1])["alert_id"] == "a1"
    get_settings.cache_clear()


async def test_unknown_channel():
    with pytest.raises(ValueError):
        await notify.send("telegram", "x")
