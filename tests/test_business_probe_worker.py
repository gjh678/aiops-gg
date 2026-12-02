# -*- coding: utf-8 -*-
"""业务探针 worker：连续失败开警、连续通过消警、告警不泄露根因。

任务二要求同症状不同根因两轮看到**同一条**业务告警，所以告警文本只能写
「下单业务探测连续失败」，不能出现 carts / redis / stopped 这类答案。
"""

from __future__ import annotations

import json

import pytest

from app import business_probe_worker
from app.business_probe import BusinessProbe, BusinessSample
from app.business_probe_worker import BusinessProbeWorker, ProbeState, advance
from app.config import get_settings


ALERTNAME = "OrderBusinessDown"


def probe(**overrides) -> BusinessProbe:
    data = dict(
        alertname=ALERTNAME,
        name="order_create",
        url="http://127.0.0.1:8084/work",
        labels={"asset_id": "host-cloud-01", "service": "ms-orders", "instance": "ms-orders:8084"},
        summary="下单业务探测连续失败",
        alert_description="业务探针在连续采样中均未通过（HTTP 200 不作为成功依据），请只读排查根因。",
        min_samples=3,
    )
    data.update(overrides)
    return BusinessProbe(**data)


def ok() -> BusinessSample:
    return BusinessSample(ok=True, reason="业务结果符合预期", status_code=200)


def bad(reason: str = "HTTP 502：业务断言未通过") -> BusinessSample:
    return BusinessSample(ok=False, reason=reason, status_code=502)


class FakeAlerts:
    def __init__(self) -> None:
        self.items: list[dict] = []
        self.resolved: list[dict] = []

    def upsert(self, items: list[dict]) -> dict:
        self.items.extend(items)
        return {"added": len(items), "updated": 0, "skipped_resolved": 0, "collapsed": 0}

    def recent(self, limit: int = 50) -> list[dict]:
        return list(reversed(self.items))[:limit]

    def resolve_by_fingerprint(self, fingerprint: str, note: str = "",
                               *, resolved_by: str = "alertmanager") -> int:
        self.resolved.append({"fingerprint": fingerprint, "resolved_by": resolved_by})
        return 1


class FakeStore:
    def __init__(self) -> None:
        self.events: list[dict] = []
        self.closed: list[str] = []

    def enqueue(self, alert: dict, *, priority: str = "P2", max_attempts: int = 3,
                cooldown_s: int = 1800):
        self.events.append({"alert": alert, "priority": priority, "cooldown_s": cooldown_s})
        return ({"id": "ev-1", "fingerprint": alert.get("fingerprint")}, True)

    def close_by_fingerprint(self, fingerprint: str, reason: str = "") -> int:
        self.closed.append(fingerprint)
        return 1


def make_worker(tmp_path, sequence: list[BusinessSample], backend: FakeAlerts,
                store: FakeStore) -> BusinessProbeWorker:
    return BusinessProbeWorker(
        {ALERTNAME: probe()},
        state_path=tmp_path / "state.json",
        fetch=lambda _probe: sequence.pop(0),
        alerts_backend=backend,
        event_store_factory=lambda _path: store,
    )


@pytest.fixture
def autodiagnose_on(monkeypatch):
    monkeypatch.setenv("AIOPS_AUTODIAGNOSE", "on")
    monkeypatch.setenv("AUTODIAGNOSE_MIN_AGE_S", "0")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def autodiagnose_off(monkeypatch):
    monkeypatch.setenv("AIOPS_AUTODIAGNOSE", "off")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# --------------------------------------------------------------------------
# 状态机
# --------------------------------------------------------------------------

def test_success_before_incident_clears_stale_first_failure():
    state = ProbeState()
    advance(state, ok=False, at="2026-12-02T14:00:00+08:00",
            fail_threshold=3, recover_threshold=3)
    assert state.first_failure_at == "2026-12-02T14:00:00+08:00"

    advance(state, ok=True, at="2026-12-02T14:00:05+08:00",
            fail_threshold=3, recover_threshold=3)
    assert state.incident_open is False
    assert state.first_failure_at == ""      # 不能把上一段抖动当成新故障起点


@pytest.mark.asyncio
async def test_three_failures_open_one_incident_and_three_passes_resolve(
    tmp_path, autodiagnose_off
):
    sequence = [bad(), bad(), ok(), bad(), bad(), bad(), ok(), ok(), ok()]
    backend, store = FakeAlerts(), FakeStore()
    worker = make_worker(tmp_path, sequence, backend, store)

    for _ in range(2):
        await worker.tick()
    assert backend.items == []                    # 两次抖动不开警

    await worker.tick()                            # 中途恢复，失败计数清零
    assert backend.items == []

    for _ in range(3):
        await worker.tick()
    assert len(backend.items) == 1                 # 连续三次失败只开一条
    assert worker.states[ALERTNAME].incident_open is True

    # 自动诊断关闭时只落告警，不入队
    assert store.events == []

    await worker.tick()
    await worker.tick()
    assert backend.resolved == []                  # 两次通过不消警

    await worker.tick()
    assert [r["fingerprint"] for r in backend.resolved] == ["business-probe:order_create"]
    assert backend.resolved[0]["resolved_by"] == "business-probe"
    assert worker.states[ALERTNAME].incident_open is False


@pytest.mark.asyncio
async def test_alert_payload_is_blind_and_registered(tmp_path, autodiagnose_off):
    backend, store = FakeAlerts(), FakeStore()
    worker = make_worker(tmp_path, [bad(), bad(), bad()], backend, store)

    await worker.tick()
    await worker.tick()
    await worker.tick()

    item = backend.items[0]
    assert item["labels"]["asset_id"] == "host-cloud-01"
    assert item["labels"]["service"] == "ms-orders"
    text = f"{item['alertname']} {item['summary']} {item['description']}".lower()
    for leaked in ("carts", "redis", "stopped", "halted", "container"):
        assert leaked not in text
    assert item["fingerprint"] == "business-probe:order_create"
    assert item["starts_at"]


@pytest.mark.asyncio
async def test_incident_survives_restart(tmp_path, autodiagnose_off):
    backend, store = FakeAlerts(), FakeStore()
    first = make_worker(tmp_path, [bad(), bad(), bad()], backend, store)
    for _ in range(3):
        await first.tick()
    assert len(backend.items) == 1

    backend2, store2 = FakeAlerts(), FakeStore()
    second = BusinessProbeWorker(
        {ALERTNAME: probe()},
        state_path=tmp_path / "state.json",
        fetch=lambda _probe: bad(),
        alerts_backend=backend2,
        event_store_factory=lambda _path: store2,
    )
    await second.tick()

    assert second.states[ALERTNAME].incident_open is True
    assert backend2.items == []                    # 重启后不重复开警
    assert second.states[ALERTNAME].alert_id


@pytest.mark.asyncio
async def test_alert_open_is_retried_after_transient_failure(tmp_path, autodiagnose_off):
    class FlakyAlerts(FakeAlerts):
        def __init__(self) -> None:
            super().__init__()
            self.calls = 0

        def upsert(self, items: list[dict]) -> dict:
            self.calls += 1
            if self.calls == 1:
                raise OSError("alerts.jsonl 暂时不可写")
            return super().upsert(items)

    backend, store = FlakyAlerts(), FakeStore()
    worker = make_worker(tmp_path, [bad(), bad(), bad(), bad()], backend, store)

    for _ in range(3):
        await worker.tick()
    assert worker.states[ALERTNAME].incident_open is True
    assert worker.states[ALERTNAME].alert_id == ""   # 第一次落库失败

    await worker.tick()
    assert len(backend.items) == 1                    # 下一轮补写成功
    assert worker.states[ALERTNAME].alert_id


# --------------------------------------------------------------------------
# 自动开案
# --------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_enqueue_once_when_autodiagnose_on(tmp_path, autodiagnose_on):
    backend, store = FakeAlerts(), FakeStore()
    worker = make_worker(tmp_path, [bad(), bad(), bad(), bad()], backend, store)

    for _ in range(3):
        await worker.tick()
    assert len(store.events) == 1
    event_alert = store.events[0]["alert"]
    assert event_alert["labels"]["asset_id"] == "host-cloud-01"
    assert store.events[0]["priority"] == "P1"

    await worker.tick()
    assert len(store.events) == 1                  # 已入队不重复烧模型


@pytest.mark.asyncio
async def test_enqueued_event_uses_live_alert_id(tmp_path, autodiagnose_on):
    """告警落库后可能被去重成已有 id；入队必须带页面上的真实 id。"""
    class DedupingAlerts(FakeAlerts):
        def upsert(self, items: list[dict]) -> dict:
            # 真实 alerts.upsert 命中已有 fingerprint 时不会改传入对象
            for item in items:
                self.items.append({**item, "id": "live-alert-1"})
            return {"added": 1, "updated": 0, "skipped_resolved": 0, "collapsed": 0}

    backend, store = DedupingAlerts(), FakeStore()
    worker = make_worker(tmp_path, [bad(), bad(), bad()], backend, store)

    for _ in range(3):
        await worker.tick()

    assert store.events and store.events[0]["alert"]["id"] == "live-alert-1"


@pytest.mark.asyncio
async def test_enqueue_bypasses_alertmanager_cooldown(tmp_path, autodiagnose_on):
    """30 分钟内第二轮同 fingerprint 盲测必须还能开新案。"""
    backend, store = FakeAlerts(), FakeStore()
    worker = make_worker(tmp_path, [bad(), bad(), bad()], backend, store)

    for _ in range(3):
        await worker.tick()

    assert store.events and store.events[0]["cooldown_s"] == 0


@pytest.mark.asyncio
async def test_resolve_closes_queued_event(tmp_path, autodiagnose_on):
    backend, store = FakeAlerts(), FakeStore()
    sequence = [bad(), bad(), bad(), ok(), ok(), ok()]
    worker = make_worker(tmp_path, sequence, backend, store)

    for _ in range(6):
        await worker.tick()

    assert [r["fingerprint"] for r in backend.resolved] == ["business-probe:order_create"]
    assert store.closed == [f"business-probe:order_create"]


@pytest.mark.asyncio
async def test_state_file_is_valid_json(tmp_path, autodiagnose_off):
    backend, store = FakeAlerts(), FakeStore()
    worker = make_worker(tmp_path, [bad()], backend, store)
    await worker.tick()

    data = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert data[ALERTNAME]["consecutive_failures"] == 1


def test_alert_includes_probe_failure_detail(tmp_path, autodiagnose_on):
    """P0-3：探针失败详情（失败断言/响应体/延迟/连续失败次数）必须进入告警与入队事件，
    诊断才能指出具体失败字段，而不是泛泛说业务不可用。"""
    import asyncio
    backend, store = FakeAlerts(), FakeStore()
    failing = BusinessSample(
        ok=False, reason="业务断言未通过：payment_status 期望 paid 实际 timeout",
        status_code=200, latency_ms=1234.5,
        checks=[
            {"path": "payment_status", "expected": "paid", "actual": "timeout", "ok": False},
            {"path": "status", "expected": "ok", "actual": "degraded", "ok": False},
        ],
        body_excerpt='{"service":"ms-orders","status":"degraded","payment_status":"timeout"}',
    )
    worker = make_worker(tmp_path, [failing, failing, failing], backend, store)
    for _ in range(3):
        asyncio.run(worker.tick())

    item = backend.items[0]
    assert "payment_status" in item["description"]
    assert "timeout" in item["description"]
    assert item["probe_detail"]["consecutive_failures"] >= 3
    assert item["probe_detail"]["failed_checks"]
    # 入队事件（诊断上下文来源）也带详情
    ev = store.events[0]["alert"]
    assert "payment_status" in ev["description"]
    # 仍不泄露根因答案
    text = f"{item['summary']} {item['description']}".lower()
    for leaked in ("carts", "redis", "stopped", "halted", "container"):
        assert leaked not in text