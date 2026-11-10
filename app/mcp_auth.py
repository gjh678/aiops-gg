"""MCP 入口的访问控制。

MCP 工具会暴露告警、工单和资产信息，不能像静态页面一样裸奔。
复用平台 ACCESS_TOKEN；未配置 ACCESS_TOKEN 时保持本地开发免鉴权。
"""

from __future__ import annotations

import secrets
from typing import Any

from starlette.responses import JSONResponse

from app.config import get_settings
from app.identity import identity_store


class MCPAuthMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        expected = get_settings().access_token
        if not expected:
            await self.app(scope, receive, send)
            return

        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        token = headers.get("x-access-token", "")
        if not token:
            auth = headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                token = auth[7:].strip()
        ok = bool(token) and (
            secrets.compare_digest(token, expected)
            or identity_store().resolve(token) is not None
        )
        if not ok:
            response = JSONResponse(
                {"detail": "MCP 需要访问令牌：X-Access-Token 或 Authorization: Bearer"},
                status_code=401,
            )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)
