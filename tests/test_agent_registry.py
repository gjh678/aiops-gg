"""Agent Tool/Expert 路由测试。"""

from app.agent.registry import registry, route_expert


def test_route_expert_keeps_intents_explainable():
    assert route_expert("最近有哪些告警和工单") == "ops_expert"
    assert route_expert("检测 8000 端口") == "runtime_expert"
    assert route_expert("系统架构文档在哪") == "knowledge_expert"
    assert route_expert("你好") == "general_expert"


def test_tool_registry_exposes_read_only_tools():
    specs = {spec.name: spec for spec in registry.specs()}
    assert "runtime_observe" in specs
    assert "alert_ticket_context" in specs
    assert all(spec.read_only for spec in specs.values())
