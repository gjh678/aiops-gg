"""工具审计的租户隔离与字段契约。"""

from __future__ import annotations

from app.agent.audit import ToolAuditStore


def test_tool_audit_records_and_filters_by_tenant(tmp_path):
    store = ToolAuditStore(tmp_path / "tool_audit.db")
    store.record(
        tenant_id="tenant-a",
        user_id="alice",
        role="owner",
        tool_name="query_metrics",
        ok=True,
        elapsed_ms=12,
    )
    store.record(
        tenant_id="tenant-b",
        user_id="bob",
        role="owner",
        tool_name="query_logs",
        ok=False,
        elapsed_ms=30,
        error="timeout",
    )

    rows = store.list_recent("tenant-a", limit=10)
    assert len(rows) == 1
    assert rows[0]["tool_name"] == "query_metrics"
    assert rows[0]["ok"] is True
    assert rows[0]["role"] == "owner"
