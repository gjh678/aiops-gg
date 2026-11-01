"""W5 上下文工程：三种策略、落盘引用、按需回读。"""

from __future__ import annotations

import json

import pytest

from agent.context import (
    ContextPolicy,
    ObservationStore,
    build_observation_text,
    estimate_tokens,
    summarize_payload,
)

BIG_LOG = "\n".join(
    f"2026-11-01T04:{i:02d}:00Z ERROR catalogue connection refused to user-db:5432 retry={i}"
    for i in range(400)
)

BIG_PAYLOAD = {
    "ok": True,
    "latency_ms": 123.4,
    "data": {
        "container": "catalogue",
        "lines": 400,
        "error_like_lines": 400,
        "log_tail": BIG_LOG,
        "sample_errors": [BIG_LOG.splitlines()[-1]],
    },
}


def test_estimate_tokens_is_proportional():
    assert estimate_tokens("a" * 300) == 100
    assert estimate_tokens("") == 1


def test_small_payload_passes_through_untouched():
    payload = {"ok": True, "data": {"count": 0}}
    text = build_observation_text(payload, tool="get_alerts", limit=1500)
    assert json.loads(text) == payload


def test_truncate_policy_caps_length():
    text = build_observation_text(
        BIG_PAYLOAD, tool="get_container_logs", policy=ContextPolicy.TRUNCATE, limit=600
    )
    assert len(text) <= 600 + 60
    assert "已截断" in text


def test_summary_policy_drops_long_text_but_keeps_numbers():
    text = build_observation_text(
        BIG_PAYLOAD, tool="get_container_logs", policy=ContextPolicy.SUMMARY, limit=800
    )
    data = json.loads(text)
    assert data["data"]["lines"] == 400
    assert data["data"]["error_like_lines"] == 400
    # 长文本不应该原样出现在摘要里
    assert BIG_LOG not in text
    assert len(text) < len(json.dumps(BIG_PAYLOAD, ensure_ascii=False)) / 2


def test_reference_policy_writes_file_and_returns_ref(tmp_path):
    store = ObservationStore(root=tmp_path)
    text = build_observation_text(
        BIG_PAYLOAD,
        tool="get_container_logs",
        policy=ContextPolicy.REFERENCE,
        store=store,
        run_id="run123",
        step=3,
        limit=800,
    )
    data = json.loads(text)
    assert data["truncated"] is True
    assert "full_ref" in data
    assert data["full_ref"]["bytes"] > 1000
    assert data["full_ref"]["ref_id"]

    # 原始数据能从落盘文件完整读回
    restored = store.load(data["full_ref"]["path"])
    assert restored["data"]["log_tail"] == BIG_LOG


def test_reference_compresses_context_dramatically(tmp_path):
    """上下文占用从 O(数据量) 降到 O(结论数) —— 这是要写进论文的数字。"""
    store = ObservationStore(root=tmp_path)
    raw_chars = len(json.dumps(BIG_PAYLOAD, ensure_ascii=False))
    text = build_observation_text(
        BIG_PAYLOAD,
        tool="get_container_logs",
        policy=ContextPolicy.REFERENCE,
        store=store,
        run_id="r",
        step=1,
        limit=800,
    )
    ratio = raw_chars / len(text)
    assert ratio > 5, f"压缩比只有 {ratio:.1f}x，说明摘要没起作用"


def test_store_isolates_runs(tmp_path):
    store = ObservationStore(root=tmp_path)
    a = store.save("runA", 1, "query_metrics", {"x": 1})
    b = store.save("runB", 1, "query_metrics", {"x": 2})
    assert a.path != b.path
    assert store.load(a.path)["x"] == 1


def test_store_sanitizes_tool_name(tmp_path):
    store = ObservationStore(root=tmp_path)
    ref = store.save("r", 1, "../../evil/name", {"ok": True})
    # 路径穿越必须被消掉：文件名里不能出现 ..
    assert ".." not in ref.path.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
    assert ref.path.endswith(".json")
    assert str(tmp_path) in ref.path


def test_summarize_handles_non_dict_data():
    text = summarize_payload({"ok": False, "error": "boom", "data": "plain string"})
    assert "boom" in text


def test_missing_ok_field_defaults_to_none():
    text = summarize_payload({"data": {"count": 1}})
    assert json.loads(text)["ok"] is None
