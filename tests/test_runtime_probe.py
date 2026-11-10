"""只读运行时观测的边界测试。"""

from app.runtime_probe import _parse_ports, check_tcp


def test_parse_ports_only_accepts_explicit_port_context():
    assert _parse_ports("帮我检测端口 8000 和 9090 端口") == [8000, 9090]
    assert _parse_ports("今天是 2026-11-10，版本 0.2.1") == []
    assert _parse_ports("检测 70000 端口") == []


def test_port_probe_rejects_unknown_host():
    result = check_tcp("example.com", 80)
    assert result["open"] is False
    assert "白名单" in result["error"]


def test_port_probe_rejects_invalid_port():
    result = check_tcp("127.0.0.1", 0)
    assert result["open"] is False
    assert "1-65535" in result["error"]
