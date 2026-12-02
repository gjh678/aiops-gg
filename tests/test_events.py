# -*- coding: utf-8 -*-
"""W2：事件队列幂等/重试/恢复 + 自动开案策略 + worker 取活。"""

from __future__ import annotations

import time
import types
from datetime import datetime, timedelta, timezone

import pytest

from app.events import EventStore
from app.policy import decide
from app.worker import DiagnosisWorker, build_query


@pytest.fixture()
def store(tmp_path):
    return EventStore(tmp_path / "events.db")


def _alert(fp="fp-1", **over):
    a = {
        "id": "a1", "fingerprint": fp, "alertname": "InstanceDown",
        "severity": "critical", "status": "firing", "instance": "10.0.0.1:9100",
        "summary": "抓取失败", "description": "up=0",
        "labels": {"asset_id": "host-a", "env": "lab"},
        "starts_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
    }
    a.update(over)
    return a


class TestEventStore:
    def test_enqueue_and_dedupe(self, store):
        ev, created = store.enqueue(_alert())
        assert created and ev["status"] == "queued" and ev["attempts"] == 0
        ev2, created2 = store.enqueue(_alert())
        assert not created2
        assert ev2["id"] == ev["id"] and ev2["repeats"] == 2

    def test_claim_finish(self, store):
        ev, _ = store.enqueue(_alert())
        got = store.claim_next()
        assert got["id"] == ev["id"] and got["status"] == "running" and got["attempts"] == 1
        assert store.claim_next() is None
        store.finish(ev["id"], "C-1")
        assert store.get(ev["id"])["status"] == "done"
        assert store.get(ev["id"])["case_id"] == "C-1"

    def test_fail_backoff(self, store):
        ev, _ = store.enqueue(_alert(), max_attempts=2)
        store.claim_next()
        assert store.fail(ev["id"], "boom") == "queued"
        row = store.get(ev["id"])
        assert row["status"] == "queued" and row["next_attempt_at"] > time.time()
        # 退避未到不能取到
        assert store.claim_next() is None
        # 手动重试清零 attempts 后可再取
        assert store.retry(ev["id"]) is True
        assert store.claim_next()["id"] == ev["id"]

    def test_fail_exhaust(self, store):
        ev, _ = store.enqueue(_alert(), max_attempts=1)
        store.claim_next()
        assert store.fail(ev["id"], "boom") == "failed"
        assert store.get(ev["id"])["status"] == "failed"

    def test_recover_stale(self, store):
        ev, _ = store.enqueue(_alert())
        store.claim_next()
        # 把 updated_at 改到很久以前，模拟 worker 崩溃
        import sqlite3
        with sqlite3.connect(store.path) as c:
            old = (datetime.now(timezone.utc) - timedelta(hours=2)).astimezone().isoformat(timespec="seconds")
            c.execute("UPDATE events SET updated_at=? WHERE id=?", (old, ev["id"]))
        assert store.recover_stale(900) == 1
        assert store.get(ev["id"])["status"] == "queued"

    def test_close_by_fingerprint(self, store):
        ev, _ = store.enqueue(_alert())
        assert store.close_by_fingerprint("fp-1") == 1
        assert store.get(ev["id"])["status"] == "cancelled"

    def test_stats(self, store):
        store.enqueue(_alert("fp-1"))
        store.enqueue(_alert("fp-2"))
        assert store.stats() == {"queued": 2}


class TestPolicy:
    def test_enqueue_critical_with_asset(self):
        d = decide(_alert())
        assert d["action"] == "enqueue" and d["priority"] == "P1"

    def test_skip_non_firing(self):
        assert decide(_alert(status="resolved"))["action"] == "skip"

    def test_skip_warning(self):
        assert decide(_alert(severity="warning"))["action"] == "skip"

    def test_skip_missing_asset(self):
        d = decide(_alert(labels={}))
        assert d["action"] == "skip" and "asset_id" in d["reason"]

    def test_skip_too_young(self):
        fresh = _alert(starts_at=datetime.now(timezone.utc).isoformat())
        d = decide(fresh, min_age_s=60)
        assert d["action"] == "skip" and "持续时间" in d["reason"]

    def test_skip_demo_target_by_default(self):
        a = _alert(labels={"asset_id": "host-a", "service": "demo-unreachable"})
        d = decide(a)
        assert d["action"] == "skip" and "跳过" in d["reason"]

    def test_tolerates_bad_timestamp(self):
        assert decide(_alert(starts_at="not-a-time"))["action"] == "enqueue"

    def test_alert_allowlist_filters_non_business_alerts(self, monkeypatch):
        from app.config import get_settings

        monkeypatch.setenv("AUTODIAGNOSE_ALERT_ALLOWLIST", "OrderBusinessDown")
        get_settings.cache_clear()

        skipped = decide(_alert(alertname="InstanceDown"))
        assert skipped["action"] == "skip" and "白名单" in skipped["reason"]

        allowed = decide(_alert(alertname="OrderBusinessDown"))
        assert allowed["action"] == "enqueue"


class TestWorker:
    async def test_tick_creates_case(self, store, tmp_path):
        class FakeOrch:
            async def start(self, query, case_id=None, alert_id=""):
                assert "InstanceDown" in query and alert_id == "a1"
                return types.SimpleNamespace(
                    case_id="C-FAKE-1",
                    status=types.SimpleNamespace(value="awaiting_approval"),
                    stop_reason="awaiting_approval",
                    to_dict=lambda: {"case_id": "C-FAKE-1", "status": "awaiting_approval"},
                )

        saved = []
        w = DiagnosisWorker(store, lambda: FakeOrch(), interval_s=0.01, timeout_s=5,
                            tickets_dir=str(tmp_path / "tickets"))
        w.tickets = types.SimpleNamespace(save=lambda case: saved.append(case))
        ev, _ = store.enqueue(_alert())

        assert await w.tick() == 1
        row = store.get(ev["id"])
        assert row["status"] == "done" and row["case_id"] == "C-FAKE-1"
        assert saved and saved[0].case_id == "C-FAKE-1"

    async def test_tick_marks_failed_on_error(self, store, tmp_path):
        class Broken:
            async def start(self, query, case_id=None, alert_id=""):
                raise RuntimeError("llm down")

        w = DiagnosisWorker(store, lambda: Broken(), interval_s=0.01, timeout_s=5,
                            tickets_dir=str(tmp_path / "tickets"))
        ev, _ = store.enqueue(_alert())
        assert await w.tick() == 1
        row = store.get(ev["id"])
        assert row["status"] == "queued" and "llm down" in row["last_error"]

    def test_build_query_contains_asset(self):
        q = build_query({"alertname": "X", "asset_id": "host-a", "severity": "critical",
                         "payload": {"instance": "1.2.3.4:9", "summary": "s", "description": "d"}})
        assert "host-a" in q and "只读诊断" in q


class TestAbortedCase:
    async def test_aborted_case_is_saved_and_not_retried(self, store, tmp_path):
        class Aborted:
            async def start(self, query, case_id=None, alert_id=""):
                return types.SimpleNamespace(
                    case_id="C-BUDGET",
                    status=types.SimpleNamespace(value="aborted"),
                    stop_reason="role_failed:diagnosis:budget",
                    role_runs=[types.SimpleNamespace(cost_usd=0.0342)],
                    to_dict=lambda: {"case_id": "C-BUDGET", "status": "aborted"},
                )

        saved = []
        w = DiagnosisWorker(store, lambda: Aborted(), interval_s=0.01, timeout_s=5,
                            tickets_dir=str(tmp_path / "tickets"))
        w.tickets = types.SimpleNamespace(save=lambda case: saved.append(case))
        ev, _ = store.enqueue(_alert())

        assert await w.tick() == 1
        row = store.get(ev["id"])
        assert row["status"] == "failed"
        assert row["case_id"] == "C-BUDGET"
        assert row["cost_usd"] == pytest.approx(0.0342)
        assert saved and saved[0].case_id == "C-BUDGET"
        assert store.claim_next() is None


class TestBudgetGuard:
    async def test_worker_pauses_when_daily_budget_exhausted(self, store, tmp_path, monkeypatch):
        import app.worker as worker_mod
        from app.config import get_settings

        monkeypatch.setenv("BUDGET_USD_PER_DAY", "0.01")
        get_settings.cache_clear()
        ev, _ = store.enqueue(_alert())
        store.add_cost(ev["id"], 0.02)

        w = worker_mod.DiagnosisWorker(store, lambda: None, interval_s=1, timeout_s=1,
                                       tickets_dir=str(tmp_path / "tickets"))
        assert await w.tick() == 0
        assert "预算" in w.last_error
        assert store.get(ev["id"])["status"] == "queued"
        get_settings.cache_clear()


class TestCooldown:
    def test_done_then_repeat_does_not_create_new(self, store):
        ev, _ = store.enqueue(_alert())
        store.claim_next(); store.finish(ev["id"], "C-1")
        ev2, created = store.enqueue(_alert())
        assert created is False and ev2["id"] == ev["id"] and ev2["repeats"] == 2

    def test_cooldown_zero_allows_new(self, store):
        ev, _ = store.enqueue(_alert())
        store.claim_next(); store.finish(ev["id"], "C-1")
        ev2, created = store.enqueue(_alert(), cooldown_s=0)
        assert created is True and ev2["id"] != ev["id"]
