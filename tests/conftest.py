"""全局测试夹具。

原则：单元测试永远不打真实 API。
所以这里强制清空 LLM_API_KEY —— 即使开发者本地 .env 里配了 key，
测试也只跑 mock 路径，不会产生费用，也不会因为网络抖动而红。
"""

import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch, tmp_path):
    # 清掉真实 key，确保测试不打 API、不花钱
    monkeypatch.setenv("LLM_API_KEY", "")
    # 清掉访问令牌，否则所有接口都会 401（需要令牌的测试会自己设置）
    monkeypatch.setenv("ACCESS_TOKEN", "")
    # 线上 .env 可能配置了赛事白名单；测试默认清空，白名单专项测试自己设置。
    monkeypatch.setenv("AUTODIAGNOSE_ALERT_ALLOWLIST", "")
    # 隔离值班台运行时开关：线上 ops/state/switches.json 可能开着自动修复，
    # 不能让它改变测试对默认开关的断言。
    from app import switches as switches_mod

    monkeypatch.setattr(switches_mod, "OVERRIDE_PATH", tmp_path / "switches.json")
    monkeypatch.setattr(switches_mod, "AUDIT_PATH", tmp_path / "switch_audit.jsonl")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
