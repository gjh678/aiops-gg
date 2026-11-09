"""访问控制：没令牌不能花钱，令牌错了要拒绝，页面本身不设防。"""

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app

SECRET = "test-token-123"


@pytest.fixture
def guarded(monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", SECRET)
    get_settings.cache_clear()
    yield TestClient(app)
    get_settings.cache_clear()


def test_diagnose_requires_token(guarded):
    resp = guarded.post("/diagnose", json={"query": "x"})
    assert resp.status_code == 401


def test_diagnose_rejects_wrong_token(guarded):
    resp = guarded.post("/diagnose", json={"query": "x"}, headers={"X-Access-Token": "nope"})
    assert resp.status_code == 403


def test_correct_header_token_passes_auth(guarded):
    """通过认证后才会因为没配 LLM key 而 503 —— 说明门是通的。"""
    resp = guarded.post("/diagnose", json={"query": "x"}, headers={"X-Access-Token": SECRET})
    assert resp.status_code == 503


def test_query_param_token_disabled_by_default(monkeypatch):
    """URL 令牌会进访问日志/历史/截图：默认不认。"""
    monkeypatch.setenv("ACCESS_TOKEN", "secret")
    monkeypatch.delenv("ALLOW_QUERY_TOKEN", raising=False)
    get_settings.cache_clear()
    c = TestClient(app)
    assert c.get("/api/overview?token=secret").status_code == 401
    get_settings.cache_clear()


def test_query_param_token_when_explicitly_enabled(monkeypatch):
    monkeypatch.setenv("ACCESS_TOKEN", "secret")
    monkeypatch.setenv("ALLOW_QUERY_TOKEN", "1")
    get_settings.cache_clear()
    c = TestClient(app)
    assert c.get("/api/overview?token=secret").status_code in (200, 503)
    get_settings.cache_clear()


def test_bearer_header_works(guarded):
    resp = guarded.post(
        "/diagnose", json={"query": "x"}, headers={"Authorization": f"Bearer {SECRET}"}
    )
    assert resp.status_code == 503


def test_home_page_is_public(guarded):
    assert guarded.get("/").status_code == 200


def test_health_is_public(guarded):
    assert guarded.get("/health").status_code == 200


def test_no_token_configured_means_open(monkeypatch):
    """本地开发：ACCESS_TOKEN 为空时不校验。"""
    monkeypatch.setenv("ACCESS_TOKEN", "")
    get_settings.cache_clear()
    client = TestClient(app)
    resp = client.post("/diagnose", json={"query": "x"})
    assert resp.status_code == 503  # 不是 401，说明没被拦
    get_settings.cache_clear()
