# -*- coding: utf-8 -*-
"""W2/W3 · 自动开案 worker。

职责边界：
- **只读诊断**：worker 只调用三岗 `orchestrator.start()`，它本身不执行任何写动作；
- **可恢复**：任务在 SQLite 里，重启后 `recover_stale()` 把 running 放回队列；
- **不拖垮 webhook**：webhook 只入队立即返回，模型调用在后台；
- **有上限**：单事件超时、失败退避、最大尝试次数。
"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from app import alerts
from app.config import get_settings
from app.events import EventStore
from app.logging import get_logger
from app.team_jobs import jobs
from team.orchestrator import new_case_id
from team.store import TicketStore

logger = get_logger(__name__)


def build_query(event: dict[str, Any]) -> str:
    p = event.get("payload") or {}
    name = event.get("alertname") or p.get("alertname") or "未知告警"
    asset = event.get("asset_id") or "-"
    instance = p.get("instance") or "-"
    summary = p.get("summary") or ""
    desc = p.get("description") or ""
    return (
        f"【告警】{name}（{event.get('severity') or '未知级别'}）\n"
        f"资产：{asset}\n实例：{instance}\n摘要：{summary}\n详情：{desc}\n"
        "请只做只读诊断：定位根因、给出证据引用与可回滚的处置建议，不要执行任何写操作。"
    )


class DiagnosisWorker:
    def __init__(
        self,
        store: EventStore,
        orchestrator_factory: Callable[[], Any],
        *,
        interval_s: float = 3.0,
        timeout_s: float = 300.0,
        tickets_dir: str = "tickets",
    ) -> None:
        self.store = store
        self._factory = orchestrator_factory
        self.interval_s = interval_s
        self.timeout_s = timeout_s
        self.tickets = TicketStore(tickets_dir)
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.last_error = ""
        self._budget_warned: set[str] = set()

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        recovered = self.store.recover_stale(get_settings().event_stale_s)
        if recovered:
            logger.warning("recovered stale events: %s", recovered)
        self._stop.clear()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                worked = await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 循环不能因单次异常退出
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.exception("worker tick failed")
                worked = 0
            if not worked:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
                except asyncio.TimeoutError:
                    pass

    async def tick(self) -> int:
        """取一条事件并跑完；返回处理条数（0 表示队列空/预算用尽）。"""
        settings = get_settings()
        spent = self.store.cost_today()
        day_budget = settings.budget_usd_per_day
        ratio = spent / day_budget if day_budget > 0 else 0.0
        if ratio >= 1.0 and "exhausted" not in self._budget_warned:
            self._budget_warned.add("exhausted")
            logger.warning("今日预算已用尽：$%.4f / $%.2f，队列暂停", spent, day_budget)
        elif ratio >= 0.95 and "critical" not in self._budget_warned:
            self._budget_warned.add("critical")
            logger.warning("今日预算即将用尽：$%.4f / $%.2f（%.0f%%）", spent, day_budget, ratio * 100)
        elif ratio >= 0.80 and "warning" not in self._budget_warned:
            self._budget_warned.add("warning")
            logger.warning("今日预算已使用 %.0f%%：$%.4f / $%.2f", ratio * 100, spent, day_budget)
        if spent >= day_budget:
            self.last_error = f"今日预算已用尽（${spent:.4f} / ${day_budget}），队列暂停"
            return 0
        event = await asyncio.to_thread(self.store.claim_next)
        if not event:
            return 0
        # 自动开案也登记进 jobs 观察器，工作台才能看到自动诊断的实时进度
        case_id = new_case_id()
        query = build_query(event)
        jobs.create(case_id, query, alert_id=event.get("alert_id", ""), source="auto")
        try:
            orchestrator = self._factory()
            case = await asyncio.wait_for(
                orchestrator.start(query, case_id=case_id, alert_id=event.get("alert_id", "")),
                timeout=self.timeout_s,
            )
            if case.status.value == "aborted":
                self.tickets.save(case)
                if event.get("alert_id"):
                    alerts.link_case(event["alert_id"], case.case_id)
                cost = sum(float(getattr(r, "cost_usd", 0) or 0) for r in getattr(case, "role_runs", []))
                self.store.add_cost(event["id"], cost)
                reason = f"三岗中止：{case.stop_reason}"
                self.last_error = reason
                self.store.fail_terminal(event["id"], reason, case.case_id)
                jobs.finish(case_id, case.to_dict())
                logger.warning("event %s aborted → failed: %s", event["id"], reason)
                return 1
            self.tickets.save(case)
            if event.get("alert_id"):
                alerts.link_case(event["alert_id"], case.case_id)
            cost = sum(float(getattr(r, "cost_usd", 0) or 0) for r in getattr(case, "role_runs", []))
            self.store.add_cost(event["id"], cost)
            if cost > settings.budget_usd_per_run:
                self.last_error = f"单事件成本 ${cost:.4f} 超过上限 ${settings.budget_usd_per_run}"
            self.store.finish(event["id"], case.case_id)
            jobs.finish(case_id, case.to_dict())
            logger.info("auto case created: %s → %s", event["id"], case.case_id)
        except Exception as exc:  # noqa: BLE001
            status = self.store.fail(event["id"], f"{type(exc).__name__}: {exc}")
            jobs.fail(case_id, f"{type(exc).__name__}: {exc}")
            logger.warning("event %s failed → %s: %s", event["id"], status, exc)
        return 1

    def status(self) -> dict[str, Any]:
        return {"running": self.running, "interval_s": self.interval_s,
                "timeout_s": self.timeout_s, "last_error": self.last_error,
                "cost_today_usd": round(self.store.cost_today(), 6),
                "budget_usd_per_day": get_settings().budget_usd_per_day,
                "stats": self.store.stats()}
