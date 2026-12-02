"""W1 验收测试：服务能起、健康检查能过、接口契约稳定。"""

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health_ok():
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"]
    assert isinstance(body["uptime_s"], (int, float))


def test_version_returns_model_info():
    resp = client.get("/version")
    assert resp.status_code == 200
    body = resp.json()
    assert {"app", "version", "provider", "model"} <= body.keys()


def test_metrics_exposes_minimal_self_observability():
    resp = client.get("/metrics")
    assert resp.status_code == 200
    text = resp.text
    assert "aiops_uptime_seconds" in text
    assert "aiops_alerts" in text
    assert "aiops_llm_configured" in text


def test_diagnose_without_key_returns_503():
    """没配 key 时不应发起任何模型调用，直接明确拒绝。"""
    resp = client.post("/diagnose", json={"query": "web 前端 5xx 飙升，请诊断"})
    assert resp.status_code == 503
    assert "LLM_API_KEY" in resp.json()["detail"]


def test_tools_endpoint_lists_registry():
    resp = client.get("/tools")
    assert resp.status_code == 200
    body = resp.json()
    assert body["count"] == 13
    assert {t["name"] for t in body["tools"]} == {
        "query_metrics",
        "query_logs",
        "get_targets",
        "get_alerts",
        "list_containers",
        "get_container_logs",
        "list_processes",
        "check_disk_usage",
        "memory_detail",
        "cgroup_memory",
        "search_knowledge",
        "network_probe",
        "redis_health",
    }


def test_diagnose_rejects_empty_query():
    resp = client.post("/diagnose", json={"query": ""})
    assert resp.status_code == 422


def test_diagnose_rejects_bad_max_steps():
    resp = client.post("/diagnose", json={"query": "x", "max_steps": 999})
    assert resp.status_code == 422
