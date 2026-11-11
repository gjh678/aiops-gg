# -*- coding: utf-8 -*-
"""进程内三岗任务观察器。

把 Agent 的每一步工具调用、岗位切换和最终结果变成可轮询事件。
工单仍会完整落盘；本模块只负责运行期间的实时可视化，服务重启后可从
``GET /api/team/{case_id}`` 读取最终工单。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


class TeamJobRegistry:
    def __init__(self, max_jobs: int = 50) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self.max_jobs = max_jobs

    def create(self, case_id: str, query: str, *, alert_id: str = "", source: str = "web") -> dict:
        job = {
            "job_id": case_id,
            "case_id": case_id,
            "query": query,
            "alert_id": alert_id,
            "source": source,
            "state": "running",
            "started_at": _now(),
            "updated_at": _now(),
            "events": [],
            "result": None,
            "error": "",
        }
        self._jobs[case_id] = job
        while len(self._jobs) > self.max_jobs:
            self._jobs.pop(next(iter(self._jobs)))
        return self.snapshot(case_id)

    def list_snapshots(self, *, limit: int = 20, source: str | None = None) -> list[dict[str, Any]]:
        """按创建时间倒序返回任务快照，供控制台发现企微发起的任务。"""
        items = list(self._jobs.values())
        if source:
            items = [item for item in items if str(item.get("source") or "") == source]
        return [dict(item) for item in reversed(items[-max(1, limit):])]

    def emit(self, event: dict[str, Any]) -> None:
        case_id = str(event.get("case_id") or "")
        job = self._jobs.get(case_id)
        if job is None:
            return
        item = dict(event)
        item["seq"] = len(job["events"]) + 1
        item.setdefault("at", _now())
        job["events"].append(item)
        job["updated_at"] = item["at"]

    def finish(self, case_id: str, result: dict[str, Any]) -> None:
        job = self._jobs.get(case_id)
        if job is None:
            return
        job["result"] = result
        status = str(result.get("status") or "")
        job["state"] = "completed" if status in {"closed", "awaiting_approval"} else "failed"
        job["updated_at"] = _now()
        job["events"].append({
            "seq": len(job["events"]) + 1,
            "type": "job_finished",
            "case_id": case_id,
            "at": job["updated_at"],
            "status": status,
        })

    def fail(self, case_id: str, error: str) -> None:
        job = self._jobs.get(case_id)
        if job is None:
            return
        job["state"] = "failed"
        job["error"] = error[:2000]
        job["updated_at"] = _now()
        job["events"].append({
            "seq": len(job["events"]) + 1,
            "type": "job_failed",
            "case_id": case_id,
            "at": job["updated_at"],
            "error": job["error"],
        })

    def snapshot(self, case_id: str) -> dict[str, Any] | None:
        job = self._jobs.get(case_id)
        return dict(job) if job is not None else None


jobs = TeamJobRegistry()
