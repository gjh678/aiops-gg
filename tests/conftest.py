"""全局测试夹具。

原则：单元测试永远不打真实 API。
所以这里强制清空 LLM_API_KEY —— 即使开发者本地 .env 里配了 key，
测试也只跑 mock 路径，不会产生费用，也不会因为网络抖动而红。
"""

import pytest

from app.config import get_settings


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    # 清掉真实 key，确保测试不打 API、不花钱
    monkeypatch.setenv("LLM_API_KEY", "")
    # 清掉访问令牌，否则所有接口都会 401（需要令牌的测试会自己设置）
    monkeypatch.setenv("ACCESS_TOKEN", "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
