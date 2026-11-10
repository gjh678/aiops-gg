"""逐调用成本账本（JSONL）。

为什么不用只存在内存里的 CostLedger：
- 服务重启后，UI 上的“今日花费”不能归零；
- 答辩要能回答“哪次调用、哪个模型、多少 token、多少钱”；
- 追加写比 SQLite 更适合单机低并发，也方便直接进论文附录。

注意：这里的金额是按本地价格表估算，不是厂商账单。
"""

from __future__ import annotations

import json
import os
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any


def _parse_at(value: str) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone()


def _role_from_tag(tag: str) -> str:
    """从 run:<case>/<role>:step:N 里解析岗位；解析不出就归为 single。"""
    value = str(tag or "")
    if value.startswith("probe:"):
        return "probe"
    if not value.startswith("run:"):
        return "single"
    body = value[4:]
    for marker in (":step:", ":conclude", ":call"):
        if marker in body:
            body = body.split(marker, 1)[0]
            break
    if "/" in body:
        role = body.rsplit("/", 1)[1]
        return role or "single"
    return "single"


def _run_id_from_tag(tag: str) -> str:
    value = str(tag or "")
    if not value.startswith("run:"):
        return ""
    body = value[4:]
    for marker in (":step:", ":conclude", ":call"):
        if marker in body:
            return body.split(marker, 1)[0]
    return body


class CostStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()

    def record(self, payload: dict[str, Any]) -> None:
        item = dict(payload)
        item.setdefault("at", datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"))
        item["run_id"] = item.get("run_id") or _run_id_from_tag(str(item.get("tag") or ""))
        item["role"] = item.get("role") or _role_from_tag(str(item.get("tag") or ""))
        line = json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(line)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass

    def records(self, *, days: int = 0) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        cutoff: datetime | None = None
        if days > 0:
            cutoff = datetime.now(timezone.utc).astimezone() - timedelta(days=days - 1)
            cutoff = cutoff.replace(hour=0, minute=0, second=0, microsecond=0)
        rows: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(item, dict):
                    continue
                if cutoff is not None:
                    at = _parse_at(str(item.get("at") or ""))
                    if at is None or at < cutoff:
                        continue
                rows.append(item)
        return rows

    def summary(self, *, days: int = 1) -> dict[str, Any]:
        rows = self.records(days=days)
        prompt = sum(int(r.get("prompt_tokens") or 0) for r in rows)
        completion = sum(int(r.get("completion_tokens") or 0) for r in rows)
        total = sum(
            int(r.get("total_tokens") or 0)
            or (int(r.get("prompt_tokens") or 0) + int(r.get("completion_tokens") or 0))
            for r in rows
        )
        cost = sum(float(r.get("cost_usd") or 0.0) for r in rows)

        def group(key: str) -> dict[str, float]:
            out: dict[str, float] = {}
            for row in rows:
                name = str(row.get(key) or "unknown")
                out[name] = out.get(name, 0.0) + float(row.get("cost_usd") or 0.0)
            return {k: round(v, 8) for k, v in sorted(out.items())}

        def group_usage(key: str) -> dict[str, dict[str, Any]]:
            out: dict[str, dict[str, Any]] = {}
            for row in rows:
                name = str(row.get(key) or "unknown")
                item = out.setdefault(
                    name,
                    {
                        "calls": 0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "cost_usd": 0.0,
                    },
                )
                item["calls"] += 1
                item["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
                item["completion_tokens"] += int(row.get("completion_tokens") or 0)
                item["total_tokens"] += int(row.get("total_tokens") or 0) or (
                    int(row.get("prompt_tokens") or 0)
                    + int(row.get("completion_tokens") or 0)
                )
                item["cost_usd"] += float(row.get("cost_usd") or 0.0)
            for item in out.values():
                item["cost_usd"] = round(item["cost_usd"], 8)
            return {k: out[k] for k in sorted(out)}

        by_day: dict[str, float] = {}
        for row in rows:
            at = _parse_at(str(row.get("at") or ""))
            day = at.date().isoformat() if at else "unknown"
            by_day[day] = by_day.get(day, 0.0) + float(row.get("cost_usd") or 0.0)

        return {
            "days": days,
            "calls": len(rows),
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "total_tokens": total,
            "cost_usd": round(cost, 8),
            "by_model": group("model"),
            "by_profile": group("profile_id"),
            "by_role": group("role"),
            "by_model_usage": group_usage("model"),
            "by_profile_usage": group_usage("profile_id"),
            "by_role_usage": group_usage("role"),
            "by_day": {k: round(v, 8) for k, v in sorted(by_day.items())},
            "as_of": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            "source": "local_price_table",
        }

    def today(self) -> dict[str, Any]:
        return self.summary(days=1)
