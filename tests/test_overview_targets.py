# -*- coding: utf-8 -*-
"""状态总览：采集目标卡片需要完整 activeTargets 列表。"""
from __future__ import annotations

import asyncio

from app import overview


def test_overview_targets_items(monkeypatch):
    class FakeClient:
        async def targets(self):
            return {"data": {"activeTargets": [
                {
                    "labels": {"job": "microservices", "instance": "ms-orders:8084"},
                    "health": "up",
                    "scrapeUrl": "http://ms-orders:8084/metrics",
                    "lastScrape": "2026-11-30T05:20:00Z",
                    "lastError": "",
                },
                {
                    "labels": {"job": "node", "instance": "node-exporter:9100"},
                    "health": "down",
                    "scrapeUrl": "http://node-exporter:9100/metrics",
                    "lastScrape": "",
                    "lastError": "connection refused",
                },
            ]}}

        async def alerts(self):
            return {"data": {"alerts": []}}

    async def fake_vector(client, promql):
        return {}

    monkeypatch.setattr(overview, "PrometheusClient", lambda: FakeClient())
    monkeypatch.setattr(overview, "_vector", fake_vector)

    data = asyncio.run(overview.build_overview())
    targets = data["targets"]

    assert targets["total"] == 2
    assert targets["down"] == 1
    assert [x["instance"] for x in targets["items"]] == [
        "ms-orders:8084", "node-exporter:9100",
    ]
    assert targets["items"][0]["health"] == "up"
    assert targets["items"][0]["scrape_url"].endswith("/metrics")
    assert targets["items"][1]["last_error"] == "connection refused"
