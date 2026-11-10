"""租户身份与访问令牌。

最小边界：
- 旧的 `ACCESS_TOKEN` 仍映射到 default/owner，保证当前单机部署不坏；
- 新租户令牌只存 SHA-256 摘要，不存明文；
- 请求身份由服务端解析，绝不接受客户端自己传 tenant_id。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException, Request, status

from app.config import get_settings

DEFAULT_TENANT = "default"
DEFAULT_USER = "owner"


@dataclass(frozen=True, slots=True)
class Identity:
    tenant_id: str
    user_id: str
    role: str = "owner"

    @property
    def scope(self) -> str:
        return f"{self.tenant_id}:{self.user_id}"


def default_identity() -> Identity:
    return Identity(DEFAULT_TENANT, DEFAULT_USER, "owner")


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class IdentityStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tenants (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE TABLE IF NOT EXISTS users (
                    id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'owner',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (id, tenant_id)
                );
                CREATE TABLE IF NOT EXISTS access_tokens (
                    token_hash TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'owner',
                    created_at TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_tokens_tenant
                    ON access_tokens(tenant_id, revoked);
                """
            )

    def create_tenant(
        self,
        tenant_id: str,
        name: str,
        *,
        user_id: str = DEFAULT_USER,
        role: str = "owner",
        token: str | None = None,
    ) -> str:
        """创建租户并返回一次性明文 token；调用方必须只展示一次。"""
        tenant_id = tenant_id.strip()
        if not tenant_id or len(tenant_id) > 64:
            raise ValueError("tenant_id 不合法")
        if not all(c.isalnum() or c in "-_" for c in tenant_id):
            raise ValueError("tenant_id 只允许字母、数字、-、_")
        raw = token or secrets.token_urlsafe(32)
        digest = token_digest(raw)
        at = _now()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO tenants(id, name, created_at) VALUES(?,?,?)",
                (tenant_id, name[:120] or tenant_id, at),
            )
            conn.execute(
                "INSERT OR IGNORE INTO users(id, tenant_id, name, role, created_at) VALUES(?,?,?,?,?)",
                (user_id, tenant_id, user_id, role, at),
            )
            conn.execute(
                "INSERT INTO access_tokens(token_hash, tenant_id, user_id, role, created_at) VALUES(?,?,?,?,?)",
                (digest, tenant_id, user_id, role, at),
            )
        return raw

    def resolve(self, token: str) -> Identity | None:
        if not token:
            return None
        digest = token_digest(token)
        with self._connect() as conn:
            row = conn.execute(
                "SELECT tenant_id, user_id, role FROM access_tokens WHERE token_hash=? AND revoked=0",
                (digest,),
            ).fetchone()
        if row is None:
            return None
        return Identity(str(row["tenant_id"]), str(row["user_id"]), str(row["role"]))

    def list_tenants(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT id, name, created_at, active FROM tenants ORDER BY created_at").fetchall()
        return [dict(row) for row in rows]


def identity_store() -> IdentityStore:
    return IdentityStore(get_settings().tenant_db_path)


def resolve_request_identity(request) -> Identity:
    """从已有 request.state 或 access token 解析身份；认证失败抛 403。"""
    cached = getattr(request.state, "identity", None)
    if isinstance(cached, Identity):
        return cached

    settings = get_settings()
    token = _extract_token(request)
    if not token:
        if not settings.access_token:
            identity = default_identity()
            request.state.identity = identity
            return identity
        raise PermissionError("缺少访问令牌")

    # 兼容旧的单机 ACCESS_TOKEN
    if settings.access_token and hmac.compare_digest(token, settings.access_token):
        identity = default_identity()
        request.state.identity = identity
        return identity

    identity = identity_store().resolve(token)
    if identity is None:
        raise PermissionError("访问令牌不正确")
    request.state.identity = identity
    return identity


async def get_identity(request: Request) -> Identity:
    """FastAPI 依赖：身份解析失败时返回 401/403，不静默降级。"""
    try:
        return resolve_request_identity(request)
    except PermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc) or "无权访问",
        ) from exc


def _extract_token(request) -> str | None:
    header = request.headers.get("X-Access-Token")
    if header:
        return header
    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    if get_settings().allow_query_token:
        return request.query_params.get("token")
    return None
