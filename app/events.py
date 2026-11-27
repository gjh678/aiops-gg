# -*- coding: utf-8 -*-
"""W2 · 持久化事件队列（SQLite）。

为什么不用内存 dict：`team_jobs` 那种结构在服务重启后全丢，方案里这条是 P0。
这里把「告警 → 事件 → 诊断任务」落成一张表，worker 从表里取活：

    queued ──claim──> running ──成功──> done
                        │
                        └──失败──> queued（退避重试）──超次──> failed

同 fingerprint 在 queued/running 期间只允许一条（部分唯一索引），
重复告警只累加 `repeats`，不会重复烧模型。
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id              TEXT PRIMARY KEY,
    fingerprint     TEXT NOT NULL,
    alert_id        TEXT NOT NULL DEFAULT '',
    alertname       TEXT NOT NULL DEFAULT '',
    asset_id        TEXT NOT NULL DEFAULT '',
    severity        TEXT NOT NULL DEFAULT '',
    status          TEXT NOT NULL DEFAULT 'queued',
    priority        TEXT NOT NULL DEFAULT 'P2',
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    repeats         INTEGER NOT NULL DEFAULT 1,
    case_id         TEXT NOT NULL DEFAULT '',
    last_error      TEXT NOT NULL DEFAULT '',
    payload         TEXT NOT NULL DEFAULT '{}',
    cost_usd        REAL NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_events_live_fp
    ON events(fingerprint) WHERE status IN ('queued', 'running');
CREATE INDEX IF NOT EXISTS idx_events_status ON events(status, next_attempt_at);
"""


def _now_iso() -> str:
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class EventStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(_SCHEMA)
            cols = {r["name"] for r in c.execute("PRAGMA table_info(events)")}
            if "cost_usd" not in cols:  # 兼容 W2 早期库
                c.execute("ALTER TABLE events ADD COLUMN cost_usd REAL NOT NULL DEFAULT 0")
            c.execute("PRAGMA journal_mode=WAL")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    # ---------- 入队 ----------
    def enqueue(self, alert: dict[str, Any], *, priority: str = "P2", max_attempts: int = 3,
                cooldown_s: int = 1800) -> tuple[dict, bool]:
        """按 fingerprint 幂等入队。返回 (事件, 是否新建)。"""
        fp = str(alert.get("fingerprint") or "")
        if not fp:
            raise ValueError("告警缺少 fingerprint，不能入队")
        now = _now_iso()
        with self._conn() as c:
            live = c.execute(
                "SELECT * FROM events WHERE fingerprint=? AND status IN ('queued','running')", (fp,)
            ).fetchone()
            if live:
                c.execute("UPDATE events SET repeats=repeats+1, updated_at=? WHERE id=?", (now, live["id"]))
                row = c.execute("SELECT * FROM events WHERE id=?", (live["id"],)).fetchone()
                return self._row(row), False
            # 冷却窗：刚处理完的同 fingerprint 告警不重复开案（Alertmanager 会周期性重发）
            if cooldown_s > 0:
                from datetime import datetime, timedelta, timezone
                cutoff = (datetime.now(timezone.utc) - timedelta(seconds=cooldown_s)).astimezone().isoformat(timespec="seconds")
                done = c.execute(
                    "SELECT * FROM events WHERE fingerprint=? AND status IN ('done','cancelled') AND updated_at>=? "
                    "ORDER BY updated_at DESC LIMIT 1", (fp, cutoff)
                ).fetchone()
                if done:
                    c.execute("UPDATE events SET repeats=repeats+1, updated_at=? WHERE id=?", (now, done["id"]))
                    row = c.execute("SELECT * FROM events WHERE id=?", (done["id"],)).fetchone()
                    return self._row(row), False
            eid = uuid.uuid4().hex[:12]
            c.execute(
                """INSERT INTO events
                   (id, fingerprint, alert_id, alertname, asset_id, severity, status, priority,
                    attempts, max_attempts, next_attempt_at, repeats, payload, created_at, updated_at)
                   VALUES (?,?,?,?,?,?, 'queued', ?, 0, ?, 0, 1, ?, ?, ?)""",
                (eid, fp, str(alert.get("id", "")), str(alert.get("alertname", "")),
                 str((alert.get("labels") or {}).get("asset_id", "")),
                 str(alert.get("severity", "")), priority, max_attempts,
                 json.dumps(alert, ensure_ascii=False), now, now),
            )
            row = c.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
            return self._row(row), True

    # ---------- 取活 ----------
    def claim_next(self, now: float | None = None) -> dict | None:
        now = now or time.time()
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM events WHERE status='queued' AND next_attempt_at<=? "
                "ORDER BY next_attempt_at, created_at LIMIT 1", (now,)
            ).fetchone()
            if not row:
                return None
            c.execute(
                "UPDATE events SET status='running', attempts=attempts+1, updated_at=? WHERE id=?",
                (_now_iso(), row["id"]),
            )
            row = c.execute("SELECT * FROM events WHERE id=?", (row["id"],)).fetchone()
            return self._row(row)

    # ---------- 结束 ----------
    def finish(self, event_id: str, case_id: str = "") -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE events SET status='done', case_id=?, last_error='', updated_at=? WHERE id=?",
                (case_id, _now_iso(), event_id),
            )

    def fail(self, event_id: str, error: str) -> str:
        """失败：未超次回 queued 并退避；超次置 failed。返回新状态。"""
        with self._conn() as c:
            row = c.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
            if not row:
                return "missing"
            attempts, max_attempts = int(row["attempts"]), int(row["max_attempts"])
            if attempts >= max_attempts:
                c.execute("UPDATE events SET status='failed', last_error=?, updated_at=? WHERE id=?",
                          (error[:1000], _now_iso(), event_id))
                return "failed"
            backoff = min(300, 15 * (2 ** max(0, attempts - 1)))
            c.execute(
                "UPDATE events SET status='queued', last_error=?, next_attempt_at=?, updated_at=? WHERE id=?",
                (error[:1000], time.time() + backoff, _now_iso(), event_id),
            )
            return "queued"

    def fail_terminal(self, event_id: str, error: str, case_id: str = "") -> str:
        """已生成工单后的失败不再重试，避免同一告警重复开案。"""
        with self._conn() as c:
            c.execute(
                "UPDATE events SET status='failed', case_id=?, last_error=?, updated_at=? WHERE id=?",
                (case_id, error[:1000], _now_iso(), event_id),
            )
        return "failed"

    def recover_stale(self, stale_s: int = 900) -> int:
        """服务重启/worker 崩溃后，把卡在 running 的事件放回队列。"""
        cutoff = time.time() - stale_s
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, updated_at FROM events WHERE status='running'"
            ).fetchall()
            n = 0
            for r in rows:
                try:
                    from datetime import datetime
                    ts = datetime.fromisoformat(r["updated_at"]).timestamp()
                except Exception:
                    ts = 0
                if ts < cutoff:
                    c.execute("UPDATE events SET status='queued', updated_at=? WHERE id=?",
                              (_now_iso(), r["id"]))
                    n += 1
            return n

    def retry(self, event_id: str) -> bool:
        with self._conn() as c:
            row = c.execute("SELECT status FROM events WHERE id=?", (event_id,)).fetchone()
            if not row or row["status"] not in ("failed", "queued", "running"):
                return False
            c.execute("UPDATE events SET status='queued', attempts=0, next_attempt_at=0, updated_at=? WHERE id=?",
                      (_now_iso(), event_id))
        return True

    def close_by_fingerprint(self, fingerprint: str, reason: str = "告警已恢复") -> int:
        """告警恢复时，未完成的事件不再跑诊断。"""
        with self._conn() as c:
            cur = c.execute(
                "UPDATE events SET status='cancelled', last_error=?, updated_at=? "
                "WHERE fingerprint=? AND status IN ('queued','running')",
                (reason, _now_iso(), fingerprint),
            )
            return cur.rowcount

    def add_cost(self, event_id: str, usd: float) -> None:
        with self._conn() as c:
            c.execute("UPDATE events SET cost_usd=cost_usd+?, updated_at=? WHERE id=?",
                      (max(0.0, float(usd)), _now_iso(), event_id))

    def cost_today(self) -> float:
        from datetime import date
        prefix = date.today().isoformat()
        with self._conn() as c:
            row = c.execute("SELECT COALESCE(SUM(cost_usd),0) v FROM events WHERE created_at LIKE ?",
                            (prefix + "%",)).fetchone()
        return float(row["v"] or 0)

    # ---------- 查询 ----------
    def get(self, event_id: str) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
        return self._row(row) if row else None

    def recent(self, limit: int = 20, status: str = "") -> list[dict]:
        with self._conn() as c:
            if status:
                rows = c.execute("SELECT * FROM events WHERE status=? ORDER BY created_at DESC LIMIT ?",
                                 (status, limit)).fetchall()
            else:
                rows = c.execute("SELECT * FROM events ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._row(r) for r in rows]

    def stats(self) -> dict[str, int]:
        with self._conn() as c:
            rows = c.execute("SELECT status, COUNT(*) n FROM events GROUP BY status").fetchall()
        return {r["status"]: int(r["n"]) for r in rows}

    @staticmethod
    def _row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["payload"] = json.loads(d.get("payload") or "{}")
        except json.JSONDecodeError:
            d["payload"] = {}
        return d
