# -*- coding: utf-8 -*-
"""飞书回调的公开校验与消息提取。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import feishu
from app.config import get_settings
from app.main import create_app


def test_feishu_challenge_and_token_check(tmp_path, monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", "")
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "verify-me")
    monkeypatch.setenv("FEISHU_DB_PATH", str(tmp_path / "feishu.db"))
    get_settings.cache_clear()
    client = TestClient(create_app())

    ok = client.post("/api/feishu/events", json={
        "type": "url_verification",
        "challenge": "challenge-123",
        "token": "verify-me",
    })
    assert ok.status_code == 200
    assert ok.json()["challenge"] == "challenge-123"

    bad = client.post("/api/feishu/events", json={
        "type": "url_verification",
        "challenge": "challenge-123",
        "token": "wrong",
    })
    assert bad.status_code == 403

    get_settings.cache_clear()


def test_feishu_extract_text_and_dedupe(tmp_path):
    payload = {
        "event": {
            "message": {
                "msg_type": "text",
                "content": '{"text":"@_user_1 帮我看一下 CPU"}',
                "message_id": "m1",
                "chat_id": "c1",
            }
        }
    }
    assert feishu.extract_text(payload) == "帮我看一下 CPU"
    store = feishu.FeishuStore(tmp_path / "feishu.db")
    assert store.claim("m1") is True
    assert store.claim("m1") is False
