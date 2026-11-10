"""把 LLM 异常翻译成前端可消费的结构化错误。

原则：
- 不在前端暴露 provider 原始响应里的凭证/完整 body；
- 区分“厂商额度不足”“平台预算闸门”“限流”“Key 无效”，
  这四类问题的处置动作完全不同。
"""

from __future__ import annotations

import re
from typing import Any

from llm.base import (
    LLMBadRequest,
    LLMBudgetExceeded,
    LLMError,
    LLMNotConfigured,
    LLMProviderError,
    LLMRateLimited,
    LLMTimeout,
)

_SECRET_RE = re.compile(
    r"(sk-[A-Za-z0-9_\-]{6,}|Bearer\s+[A-Za-z0-9._\-]+|api[_-]?key[\"'\s:=]+[A-Za-z0-9._\-]+)",
    re.IGNORECASE,
)


def redact(text: str, limit: int = 500) -> str:
    """截断并打码，避免错误详情把 Key 带进日志/页面。"""
    value = _SECRET_RE.sub("***", str(text or ""))
    return value[:limit]


def classify_llm_error(exc: BaseException) -> dict[str, Any]:
    """返回稳定的错误码、用户提示和建议动作。"""
    code = getattr(exc, "code", "") or ""
    status_code = getattr(exc, "status_code", None)
    provider_code = getattr(exc, "provider_code", "") or ""
    retryable = bool(getattr(exc, "retryable", False))

    # 有些 provider 把额度错误塞进 code/type/body，而不是只用 HTTP 402。
    raw = " ".join(
        [
            str(getattr(exc, "provider_code", "") or ""),
            str(getattr(exc, "detail", "") or ""),
            str(exc),
        ]
    ).lower()
    if (
        "insufficient_quota" in raw
        or "quota_exceeded" in raw
        or "billing" in raw
        or "余额" in raw
        or "额度" in raw
        or status_code == 402
    ):
        code = "quota_exhausted"
    elif code in {"rate_limited"} or status_code == 429:
        code = "rate_limited"
    elif status_code in {401} or "invalid_api_key" in raw or "unauthorized" in raw:
        code = "auth_failed"
    elif status_code in {403} or "permission" in raw or "forbidden" in raw:
        code = "permission_denied"
    elif isinstance(exc, LLMBudgetExceeded):
        code = "platform_budget_exceeded"
    elif isinstance(exc, LLMNotConfigured):
        code = "not_configured"
    elif isinstance(exc, LLMTimeout):
        code = getattr(exc, "code", "") or "upstream_timeout"
    elif isinstance(exc, LLMBadRequest):
        if "context_length" in raw or "maximum context" in raw or "too many tokens" in raw:
            code = "context_length_exceeded"
        else:
            code = getattr(exc, "code", "") or "bad_request"
    elif not code:
        code = "provider_error"

    labels: dict[str, tuple[str, str]] = {
        "quota_exhausted": (
            "该 API Key 额度不足",
            "请充值、更换 Key，或切换到其他模型",
        ),
        "auth_failed": (
            "API Key 无效或已失效",
            "请在服务端更新 Key 后重试",
        ),
        "permission_denied": (
            "该 Key 无权访问此模型",
            "请确认账号权限，或切换模型",
        ),
        "rate_limited": (
            "模型服务限流",
            "请稍后重试；降低并发或等待额度恢复",
        ),
        "platform_budget_exceeded": (
            "平台预算已用尽",
            "请调整单次/当日预算，或切换更便宜的模型",
        ),
        "not_configured": (
            "未配置模型密钥",
            "请在服务端配置 Key 后重试",
        ),
        "context_length_exceeded": (
            "上下文超出模型限制",
            "请缩短输入或改用长上下文模型",
        ),
        "upstream_timeout": (
            "模型服务超时",
            "请稍后重试；检查网络与 provider 状态",
        ),
        "upstream_error": (
            "模型服务暂时不可用",
            "请稍后重试；如持续失败请切换模型",
        ),
        "bad_request": (
            "模型请求被拒绝",
            "请检查模型名、参数或该模型是否支持工具调用",
        ),
        "provider_error": (
            "模型调用失败",
            "请查看服务日志，或切换模型",
        ),
    }
    title, action = labels.get(code, labels["provider_error"])

    return {
        "code": code,
        "title": title,
        "message": getattr(exc, "user_message", "") or title,
        "action": action,
        "status_code": status_code,
        "provider_code": redact(provider_code, 120),
        "detail": redact(getattr(exc, "detail", "") or str(exc)),
        "retryable": retryable,
        "type": type(exc).__name__,
    }


def error_from_status(
    status_code: int,
    *,
    message: str = "",
    provider_code: str = "",
) -> dict[str, Any]:
    """给 probe/switch 这种没有异常对象的场景用。"""
    if status_code == 402:
        code = "quota_exhausted"
    elif status_code == 401:
        code = "auth_failed"
    elif status_code == 403:
        code = "permission_denied"
    elif status_code == 429:
        code = "rate_limited"
    elif status_code >= 500:
        code = "upstream_error"
    else:
        code = "bad_request"
    # 构造一个轻量异常，复用统一文案。
    if code == "rate_limited":
        exc: LLMError = LLMRateLimited(message or "模型服务限流", status_code=status_code)
    elif code == "quota_exhausted":
        exc = LLMProviderError(
            message or "额度不足",
            status_code=status_code,
            provider_code=provider_code,
            code=code,
            user_message="该 API Key 额度不足，请充值或切换模型",
        )
    elif code == "auth_failed":
        exc = LLMProviderError(
            message or "Key 无效",
            status_code=status_code,
            provider_code=provider_code,
            code=code,
            user_message="API Key 无效或已失效，请在服务端更新",
        )
    elif code == "permission_denied":
        exc = LLMProviderError(
            message or "无权限",
            status_code=status_code,
            provider_code=provider_code,
            code=code,
            user_message="该 Key 无权访问此模型",
        )
    else:
        exc = LLMProviderError(
            message or "模型调用失败",
            status_code=status_code,
            provider_code=provider_code,
            code=code,
            retryable=status_code >= 500,
        )
    return classify_llm_error(exc)
