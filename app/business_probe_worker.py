# -*- coding: utf-8 -*-
"""业务探针 worker：连续失败 → 标准告警 → 自动开案；连续通过 → 消警。

为什么不让演练脚本直接 POST 告警：
- 那样告警内容是脚本选的，等于把根因答案喂给 Agent；
- 任务二要求「同症状、不同根因」，两轮必须产生**同一条**业务告警；
- 这里只把探针看到的业务结果写进告警，不写容器、进程或依赖的故障答案。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from app import alerts as alerts_module
from app import business_probe as business_probe_module
from app import policy
from app.config import get_settings
from app.events import EventStore
from app.switches import effective_switches


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@dataclass
class ProbeState:
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    incident_open: bool = False
    first_failure_at: str = ""
    opened_at: str = ""
    resolved_at: str = ""
    alert_id: str = ""
    queued: bool = False
    last_reason: str = ""
    last_sample_at: str = ""
    last_decision: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ProbeState":
        known = set(cls.__dataclass_fields__)
        return cls(**{k: v for k, v in (data or {}).items() if k in known})


def advance(
    state: ProbeState,
    *,
    ok: bool,
    at: str,
    fail_threshold: int,
    recover_threshold: int,
) -> list[str]:
    """推进一次采样，返回需要执行的动作：open / enqueue / resolve。"""
    state.last_sample_at = at
    if ok:
        state.consecutive_successes += 1
        state.consecutive_failures = 0
        if state.incident_open and state.consecutive_successes >= recover_threshold:
            state.incident_open = False
            state.queued = False
            state.first_failure_at = ""
            state.resolved_at = at
            return ["resolve"]
        if not state.incident_open:
            # 事故尚未成立时的抖动恢复：下次失败要重新计时，不能沿用旧起点
            state.first_failure_at = ""
        return []

    state.consecutive_failures += 1
    state.consecutive_successes = 0
    if not state.first_failure_at:
        state.first_failure_at = at
    if not state.incident_open:
        if state.consecutive_failures < fail_threshold:
            return []
        state.incident_open = True
        state.opened_at = at
        state.queued = False
        return ["open", "enqueue"]
    return ["enqueue"]


class BusinessProbeWorker:
    """周期性跑业务探针；只产生业务告警，不执行任何写操作。"""

    def __init__(
        self,
        probes: dict[str, business_probe_module.BusinessProbe],
        *,
        interval_s: float = 5.0,
        fail_threshold: int = 3,
        recover_threshold: int = 3,
        state_path: str | Path = "ops/state/business_probe_state.json",
        fetch: Callable[[business_probe_module.BusinessProbe], business_probe_module.BusinessSample] | None = None,
        alerts_backend: Any | None = None,
        event_store_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.probes = probes
        self.interval_s = max(0.5, float(interval_s))
        self.fail_threshold = max(1, int(fail_threshold))
        self.recover_threshold = max(1, int(recover_threshold))
        self.state_path = Path(state_path)
        self.fetch = fetch
        self.alerts = alerts_backend or alerts_module
        self.event_store_factory = event_store_factory or EventStore
        self.states: dict[str, ProbeState] = self._load_states()
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.last_error = ""
        self.last_tick_at = ""

    # ---- 生命周期 ----

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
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
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 循环不能因单次异常退出
                self.last_error = f"{type(exc).__name__}: {exc}"
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
            except asyncio.TimeoutError:
                pass

    # ---- 单轮采样 ----

    async def tick(self) -> dict[str, Any]:
        result: dict[str, Any] = {"checked": 0, "opened": [], "resolved": [], "enqueued": []}
        for name, probe in self.probes.items():
            result["checked"] += 1
            state = self.states.setdefault(name, ProbeState())
            at = _now()
            try:
                sample = await asyncio.to_thread(self.fetch or business_probe_module.run_sample, probe)
            except Exception as exc:  # 探针自身失败按未通过处理
                sample = business_probe_module.BusinessSample(
                    ok=False, reason=f"业务探针执行失败：{type(exc).__name__}: {exc}"
                )
            state.last_reason = sample.reason
            actions = advance(
                state, ok=sample.ok, at=at,
                fail_threshold=self.fail_threshold,
                recover_threshold=self.recover_threshold,
            )
            item = self._alert_item(probe, state, at, sample)
            if "open" in actions:
                self._open(probe, state, item)
                result["opened"].append(name)
            elif state.incident_open and not state.alert_id:
                # 上一轮告警落库失败：事故已成立但页面上没有告警，下一轮补写
                self._open(probe, state, item)
            # 落库可能命中已有 fingerprint 并返回另一条记录；
            # 入队/联单必须用页面上的真实 alert id。
            item["id"] = state.alert_id or item["id"]
            if "enqueue" in actions:
                if self._maybe_enqueue(probe, state, item):
                    result["enqueued"].append(name)
            if "resolve" in actions:
                self._resolve(probe, state)
                result["resolved"].append(name)

        self.last_tick_at = _now()
        self._save_states()
        return result

    # ---- 告警与事件 ----

    def _alert_item(
        self, probe: business_probe_module.BusinessProbe, state: ProbeState, at: str,
        sample: business_probe_module.BusinessSample | None = None,
    ) -> dict[str, Any]:
        labels = {"alertname": probe.alertname, "severity": "critical", "probe": probe.name}
        labels.update(probe.labels)
        labels = {str(k): str(v) for k, v in labels.items()}
        # P0-3：把探针观测到的具体失败详情写进告警，诊断才能指出失败字段而非泛泛而谈。
        # 只写业务观测结果，不写容器/依赖故障答案（保持盲测同症状）。
        base_desc = probe.alert_description or "业务探针连续采样未通过，请只读排查根因。"
        detail: dict[str, Any] = {
            "url": probe.url, "timeout_s": probe.timeout_s,
            "consecutive_failures": state.consecutive_failures,
            "first_failure_at": state.first_failure_at or at,
            "last_sample_at": state.last_sample_at or at,
        }
        lines = [f"探针 URL：{probe.url}（超时 {probe.timeout_s}s）"]
        if sample is not None:
            detail.update(status_code=sample.status_code,
                          latency_ms=round(sample.latency_ms, 1), reason=sample.reason)
            lines.append(f"最近采样：HTTP {sample.status_code}，耗时 {round(sample.latency_ms, 1)}ms，{sample.reason}")
            failed = [c for c in (sample.checks or []) if not c.get("ok")]
            if failed:
                detail["failed_checks"] = failed[:4]
                lines.append("失败断言：" + "；".join(
                    f"{c.get('path')} 期望 {c.get('expected')} 实际 {c.get('actual')}" for c in failed[:4]))
            if sample.body_excerpt:
                detail["body_excerpt"] = sample.body_excerpt[:200]
                lines.append(f"响应体摘要：{sample.body_excerpt[:200]}")
        lines.append(f"连续失败 {state.consecutive_failures} 次；首次失败 {state.first_failure_at or at}；最近采样 {state.last_sample_at or at}")
        return {
            "id": state.alert_id or uuid.uuid4().hex[:10],
            "received_at": at,
            "status": "firing",
            "state": "open",
            "case_id": "",
            "alertname": probe.alertname,
            "severity": "critical",
            "instance": labels.get("instance", ""),
            "service": labels.get("service", ""),
            "labels": labels,
            "summary": probe.summary or f"{probe.name or probe.alertname} 业务探针连续失败",
            "description": base_desc + "\n" + "\n".join(lines),
            "probe_detail": detail,
            "starts_at": state.first_failure_at or at,
            "fingerprint": f"business-probe:{probe.name or probe.alertname}",
            "group_key": f"{probe.alertname}|{labels.get('service', '')}|",
            "source": "business-probe",
            "data_class": "active_probe",
        }

    def _open(self, probe: business_probe_module.BusinessProbe, state: ProbeState,
              item: dict[str, Any]) -> None:
        try:
            self.alerts.upsert([item])
            for live in self.alerts.recent(200):
                if live.get("fingerprint") == item["fingerprint"]:
                    state.alert_id = str(live.get("id") or item["id"])
                    break
            else:
                state.alert_id = str(item["id"])
        except Exception as exc:  # noqa: BLE001 - 告警落库失败下一轮会重试
            self.last_error = f"open alert failed: {type(exc).__name__}: {exc}"

    def _maybe_enqueue(self, probe: business_probe_module.BusinessProbe,
                       state: ProbeState, item: dict[str, Any]) -> bool:
        if state.queued:
            return False
        settings = get_settings()
        if not effective_switches().autodiagnose:
            state.last_decision = "自动诊断未开启，只落告警"
            return False
        decision = policy.decide(
            item,
            min_severity=settings.autodiagnose_min_severity,
            min_age_s=settings.autodiagnose_min_age_s,
            skip_services=settings.autodiagnose_skip_services,
        )
        state.last_decision = str(decision.get("reason") or "")
        if decision.get("action") != "enqueue":
            return False
        try:
            store = self.event_store_factory(settings.event_db_path)
            store.enqueue(
                item,
                priority=str(decision.get("priority") or "P2"),
                max_attempts=settings.event_max_attempts,
                # Alertmanager 的 30 分钟 fingerprint 冷却会把下一轮盲测挡掉；
                # 本 worker 已用 incident_open/queued 去重，跨事故应开新案。
                cooldown_s=0,
            )
        except Exception as exc:  # noqa: BLE001 - 入队失败下一轮重试
            self.last_error = f"enqueue failed: {type(exc).__name__}: {exc}"
            return False
        state.queued = True
        return True

    def _resolve(self, probe: business_probe_module.BusinessProbe, state: ProbeState) -> None:
        fingerprint = f"business-probe:{probe.name or probe.alertname}"
        note = f"业务探针连续 {self.recover_threshold} 次通过，告警恢复"
        try:
            self.alerts.resolve_by_fingerprint(
                fingerprint, note, resolved_by="business-probe"
            )
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"resolve alert failed: {type(exc).__name__}: {exc}"
        try:
            settings = get_settings()
            self.event_store_factory(settings.event_db_path).close_by_fingerprint(fingerprint, note)
        except Exception as exc:  # noqa: BLE001
            self.last_error = f"close event failed: {type(exc).__name__}: {exc}"
        state.alert_id = ""

    # ---- 状态持久化 ----

    def _load_states(self) -> dict[str, ProbeState]:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {
            str(name): ProbeState.from_dict(raw)
            for name, raw in data.items()
            if isinstance(raw, dict)
        }

    def _save_states(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps({n: s.to_dict() for n, s in self.states.items()},
                           ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self.state_path)
        except OSError as exc:
            self.last_error = f"save state failed: {type(exc).__name__}: {exc}"

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "interval_s": self.interval_s,
            "fail_threshold": self.fail_threshold,
            "recover_threshold": self.recover_threshold,
            "last_tick_at": self.last_tick_at,
            "last_error": self.last_error,
            "probes": {name: state.to_dict() for name, state in self.states.items()},
        }