"""服务器一键接入：一次性注册令牌与待激活资产。

平台前端生成命令，新服务器执行脚本后凭一次性 token 调注册接口；token 只存
SHA-256 摘要，且只能成功使用一次，避免把平台主 ACCESS_TOKEN 发给被接入机器。
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import get_settings


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class OnboardingStore:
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
                CREATE TABLE IF NOT EXISTS onboardings (
                    id TEXT PRIMARY KEY,
                    token_hash TEXT NOT NULL UNIQUE,
                    tenant_id TEXT NOT NULL,
                    created_by TEXT NOT NULL,
                    asset_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    claimed_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_onboarding_tenant
                    ON onboardings(tenant_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_onboarding_status
                    ON onboardings(status, created_at);
                """
            )

    def create(
        self,
        *,
        tenant_id: str,
        user_id: str,
        asset: dict[str, Any],
    ) -> dict[str, Any]:
        raw_token = secrets.token_urlsafe(32)
        digest = hashlib.sha256(raw_token.encode("utf-8")).hexdigest()
        onboarding_id = secrets.token_hex(12)
        at = _now()
        payload = json.dumps(asset, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO onboardings(
                    id, token_hash, tenant_id, created_by, asset_json, status,
                    created_at
                ) VALUES(?,?,?,?,?, 'pending', ?)
                """,
                (onboarding_id, digest, tenant_id, user_id, payload, at),
            )
        return {
            "id": onboarding_id,
            "token": raw_token,
            "tenant_id": tenant_id,
            "asset": dict(asset),
            "status": "pending",
            "created_at": at,
            "command_token": raw_token,
        }

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        try:
            item["asset"] = json.loads(item.pop("asset_json") or "{}")
        except json.JSONDecodeError:
            item["asset"] = {}
        item.pop("token_hash", None)
        return item

    def find_by_token(self, token: str) -> dict[str, Any] | None:
        if not token:
            return None
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM onboardings WHERE token_hash=? AND status='pending'",
                (digest,),
            ).fetchone()
        return self._row_to_dict(row) if row else None

    def list_for_tenant(self, tenant_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM onboardings WHERE tenant_id=? ORDER BY created_at DESC LIMIT ?",
                (tenant_id, max(1, min(int(limit), 200))),
            ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def activate(self, onboarding_id: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE onboardings SET status='active', claimed_at=? WHERE id=? AND status='pending'",
                (_now(), onboarding_id),
            )

    def fail(self, onboarding_id: str, error: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE onboardings SET status='error', error=? WHERE id=?",
                (error[:500], onboarding_id),
            )

    def cancel(self, onboarding_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE onboardings SET status='cancelled' WHERE id=? AND status='pending'",
                (onboarding_id,),
            )
            return cur.rowcount > 0


def get_onboarding_store() -> OnboardingStore:
    return OnboardingStore(get_settings().onboarding_db_path)
