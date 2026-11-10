"""聊天会话与消息持久化（SQLite）。

单机单用户场景不需要引入 Redis/Postgres；SQLite 足够支撑：
- 多会话列表；
- 每个会话的历史消息；
- 引用来源 JSON；
- 页面刷新/服务重启后仍能恢复。
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class ChatStore:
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
                CREATE TABLE IF NOT EXISTS conversations (
                    id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    conversation_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    citations TEXT NOT NULL DEFAULT '[]',
                    tool_calls TEXT NOT NULL DEFAULT '[]',
                    cost_usd REAL NOT NULL DEFAULT 0,
                    model TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_chat_conv_client
                    ON conversations(client_id, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_chat_msg_conv
                    ON messages(conversation_id, id);
                """
            )
            # 旧库平滑升级：CREATE TABLE IF NOT EXISTS 不会补列
            columns = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(messages)").fetchall()
            }
            if "tool_calls" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN tool_calls TEXT NOT NULL DEFAULT '[]'")
            if "cost_usd" not in columns:
                conn.execute("ALTER TABLE messages ADD COLUMN cost_usd REAL NOT NULL DEFAULT 0")

    def list_conversations(self, client_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.*,
                       (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id) AS message_count,
                       (SELECT content FROM messages m WHERE m.conversation_id = c.id
                        ORDER BY m.id DESC LIMIT 1) AS last_message
                FROM conversations c
                WHERE c.client_id = ?
                ORDER BY c.updated_at DESC
                """,
                (client_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_conversation(self, client_id: str, title: str = "新会话") -> dict[str, Any]:
        cid = uuid.uuid4().hex
        at = _now()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO conversations(id, client_id, title, created_at, updated_at) VALUES(?,?,?,?,?)",
                (cid, client_id, title[:80] or "新会话", at, at),
            )
        return self.get_conversation(cid, client_id) or {}

    def get_conversation(self, conversation_id: str, client_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM conversations WHERE id=? AND client_id=?",
                (conversation_id, client_id),
            ).fetchone()
            if row is None:
                return None
            messages = conn.execute(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
        data = dict(row)
        data["messages"] = [self._message_dict(m) for m in messages]
        return data

    def list_messages(self, conversation_id: str, client_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM conversations WHERE id=? AND client_id=?",
                (conversation_id, client_id),
            ).fetchone()
            if row is None:
                return []
            rows = conn.execute(
                "SELECT * FROM messages WHERE conversation_id=? ORDER BY id ASC",
                (conversation_id,),
            ).fetchall()
        return [self._message_dict(r) for r in rows]

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        *,
        citations: list[dict[str, Any]] | None = None,
        tool_calls: list[dict[str, Any]] | None = None,
        cost_usd: float = 0.0,
        model: str = "",
    ) -> dict[str, Any]:
        at = _now()
        citations_json = json.dumps(citations or [], ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conv = conn.execute(
                "SELECT id, title FROM conversations WHERE id=?",
                (conversation_id,),
            ).fetchone()
            if conv is None:
                raise KeyError(f"会话不存在：{conversation_id}")
            cur = conn.execute(
                """
                INSERT INTO messages(conversation_id, role, content, citations, tool_calls, cost_usd, model, created_at)
                VALUES(?,?,?,?,?,?,?,?)
                """,
                (conversation_id, role, content, citations_json,
                 json.dumps(tool_calls or [], ensure_ascii=False), float(cost_usd or 0), model, at),
            )
            title = conv["title"]
            if role == "user" and (not title or title == "新会话"):
                title = content.strip().replace("\n", " ")[:40] or "新会话"
            conn.execute(
                "UPDATE conversations SET title=?, updated_at=? WHERE id=?",
                (title, at, conversation_id),
            )
            message_id = cur.lastrowid
        return {
            "id": message_id,
            "conversation_id": conversation_id,
            "role": role,
            "content": content,
            "citations": citations or [],
            "tool_calls": tool_calls or [],
            "cost_usd": float(cost_usd or 0),
            "model": model,
            "created_at": at,
        }

    def delete_conversation(self, conversation_id: str, client_id: str) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM conversations WHERE id=? AND client_id=?",
                (conversation_id, client_id),
            ).fetchone()
            if row is None:
                return False
            conn.execute("DELETE FROM messages WHERE conversation_id=?", (conversation_id,))
            conn.execute("DELETE FROM conversations WHERE id=?", (conversation_id,))
        return True

    @staticmethod
    def _message_dict(row: sqlite3.Row) -> dict[str, Any]:
        try:
            citations = json.loads(row["citations"] or "[]")
        except json.JSONDecodeError:
            citations = []
        try:
            tool_calls = json.loads(row["tool_calls"] or "[]")
        except (json.JSONDecodeError, KeyError):
            tool_calls = []
        return {
            "id": row["id"],
            "conversation_id": row["conversation_id"],
            "role": row["role"],
            "content": row["content"],
            "citations": citations if isinstance(citations, list) else [],
            "tool_calls": tool_calls if isinstance(tool_calls, list) else [],
            "cost_usd": float(row["cost_usd"] or 0),
            "model": row["model"],
            "created_at": row["created_at"],
        }
