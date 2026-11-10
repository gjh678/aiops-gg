"""工具调用审计：租户、用户、工具、耗时、失败原因。"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import get_settings


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class ToolAuditStore:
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tool_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    elapsed_ms INTEGER NOT NULL DEFAULT 0,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_tool_audit_tenant_time "
                "ON tool_audit(tenant_id, created_at)"
            )

    def record(
        self,
        *,
        tenant_id: str,
        user_id: str,
        role: str,
        tool_name: str,
        ok: bool,
        elapsed_ms: int,
        error: str | None = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tool_audit(
                    tenant_id, user_id, role, tool_name, ok, elapsed_ms, error, created_at
                ) VALUES(?,?,?,?,?,?,?,?)
                """,
                (tenant_id, user_id, role, tool_name, 1 if ok else 0,
                 int(elapsed_ms), (error or "")[:500], _now()),
            )

    def list_recent(self, tenant_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT tenant_id, user_id, role, tool_name, ok, elapsed_ms, error, created_at "
                "FROM tool_audit WHERE tenant_id=? ORDER BY id DESC LIMIT ?",
                (tenant_id, max(1, min(int(limit), 200))),
            ).fetchall()
        return [{**dict(row), "ok": bool(row["ok"])} for row in rows]


def record_tool_trace(
    trace: dict[str, Any],
    *,
    tenant_id: str,
    user_id: str,
    role: str,
) -> None:
    """把 AgentTrace 写入审计表；失败不能影响聊天。"""
    try:
        ToolAuditStore(get_settings().tool_audit_db_path).record(
            tenant_id=tenant_id,
            user_id=user_id,
            role=role,
            tool_name=str(trace.get("name") or "unknown"),
            ok=bool(trace.get("ok", True)),
            elapsed_ms=int(trace.get("elapsed_ms") or 0),
            error=str(trace.get("error") or ""),
        )
    except Exception:
        pass
