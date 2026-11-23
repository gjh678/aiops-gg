# -*- coding: utf-8 -*-
"""P1 容量预测：趋势、阈值和未知预测。"""

from __future__ import annotations

from app.capacity import build_forecasts


def _item(instance, device, mountpoint, fstype, value):
    return {
        "metric": {
            "instance": instance,
            "device": device,
            "mountpoint": mountpoint,
            "fstype": fstype,
        },
        "value": [1700000000, str(value)],
    }


def test_build_forecasts_detects_capacity_risk():
    avail = [_item("node:9100", "/dev/vda1", "/", "ext4", 100_000_000)]
    size = [_item("node:9100", "/dev/vda1", "/", "ext4", 200_000_000)]
    predicted = [_item("node:9100", "/dev/vda1", "/", "ext4", 20_000_000)]

    result = build_forecasts(avail, size, predicted, horizon_days=7)

    assert len(result) == 1
    assert result[0]["used_percent"] == 50.0
    assert result[0]["prediction_available"] is True
    assert result[0]["days_to_full"] < 10
    assert result[0]["severity"] == "warning"


def test_build_forecasts_marks_missing_prediction_as_unknown():
    avail = [_item("node:9100", "/dev/vda1", "/", "ext4", 100_000_000)]
    size = [_item("node:9100", "/dev/vda1", "/", "ext4", 200_000_000)]

    result = build_forecasts(avail, size, [])

    assert result[0]["severity"] == "unknown"
    assert result[0]["prediction_available"] is False
    assert result[0]["days_to_full"] is None


def test_build_forecasts_sorts_warning_before_unknown():
    avail = [
        _item("a:9100", "/dev/a", "/", "ext4", 100_000_000),
        _item("b:9100", "/dev/b", "/", "ext4", 100_000_000),
    ]
    size = [
        _item("a:9100", "/dev/a", "/", "ext4", 200_000_000),
        _item("b:9100", "/dev/b", "/", "ext4", 200_000_000),
    ]
    predicted = [_item("a:9100", "/dev/a", "/", "ext4", 10_000_000)]

    result = build_forecasts(avail, size, predicted)

    assert result[0]["instance"] == "a:9100"
    assert result[0]["severity"] == "warning"
    assert result[1]["severity"] == "unknown"
