"""访问控制。

为什么必须要有：
- /diagnose 每次调用都花真金白银（约 1 分钱），公网裸奔等于给陌生人开钱包；
- /api/overview 会暴露你服务器的资源状况，也是信息泄露。

设计：
- `ACCESS_TOKEN` 留空 → 不校验（本地开发友好）；
- 配了 → 所有 `/api/*` 与 `/diagnose` 都要求令牌；
- 令牌可放在 `X-Access-Token` 头，或 `?token=` 查询参数（方便浏览器直接打开）。

页面本身不校验 —— 它只是个空壳，拿不到数据也没用。
"""

from __future__ import annotations

import secrets

from fastapi import HTTPException, Request, status

from app.config import get_settings
from app.identity import identity_store

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_TOKEN_HEADER = "X-Access-Token"


def _extract_token(request: Request) -> str | None:
    header = request.headers.get(_TOKEN_HEADER)
    if header:
        return header
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    # 仅显式开启时才接受 URL 令牌（默认关闭，避免进访问日志）
    if get_settings().allow_query_token:
        return request.query_params.get("token")
    return None


async def require_access(request: Request) -> None:
    """FastAPI 依赖：校验访问令牌。"""
    expected = get_settings().access_token
    if not expected:
        return  # 未配置 = 不启用

    provided = _extract_token(request)
    if not provided:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="缺少访问令牌：请在请求头 X-Access-Token 或 URL 参数 ?token= 中提供",
        )
    # 用常量时间比较，避免时序侧信道
    if secrets.compare_digest(provided, expected):
        return
    # 多租户令牌只存摘要；认证通过后由 get_identity 解析 tenant/user
    if identity_store().resolve(provided) is not None:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="访问令牌不正确",
    )
