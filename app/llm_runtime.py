"""平台级 LLM 运行时单例。

单独放一层，避免 API 路由、worker、team_routes 各自 new 一个 client，
导致“切换了模型但 worker 还在用旧模型”。
"""

from __future__ import annotations

from app.config import get_settings
from app.cost_store import CostStore
from llm.runtime import LLMRuntime

_runtime: LLMRuntime | None = None


def get_runtime() -> LLMRuntime:
    global _runtime
    if _runtime is None:
        settings = get_settings()
        _runtime = LLMRuntime(
            settings,
            cost_store=CostStore(settings.cost_log_path),
            state_path=settings.llm_state_path,
        )
    return _runtime


def reset_runtime() -> None:
    """测试/配置重载用；生产切换 profile 不需要销毁整个 runtime。"""
    global _runtime
    _runtime = None
