"""工具层：schema 契约、截断行为、错误降级。"""

import json

import pytest

from tools.cgroup_tools import CgroupMemoryTool
from tools.docker_tools import ListContainersTool
from tools.host_detail_tools import CheckDiskUsageTool, MemoryDetailTool, parse_size
from tools.prometheus import GetAlertsTool, GetTargetsTool, QueryMetricsTool
from tools.registry import ToolRegistry, build_default_registry
from tools.system_tools import ListProcessesTool


class FakePrometheusClient:
    """不碰网络，固定返回值。"""

    def __init__(self, series_count: int = 3, fail: bool = False) -> None:
        self.series_count = series_count
        self.fail = fail

    async def query(self, promql: str):
        if self.fail:
            raise RuntimeError("connection refused")
        return {
            "status": "success",
            "data": {
                "resultType": "vector",
                "result": [
                    {
                        "metric": {"__name__": "node_cpu_seconds_total", "instance": f"n{i}", "job": "node"},
                        "value": [1762000000, str(i)],
                    }
                    for i in range(self.series_count)
                ],
            },
        }

    async def targets(self):
        return {
            "status": "success",
            "data": {
                "activeTargets": [
                    {"labels": {"job": "node", "instance": "node-exporter:9100"}, "health": "up", "lastError": ""},
                    {"labels": {"job": "prometheus", "instance": "localhost:9090"}, "health": "down", "lastError": "context deadline"},
                ]
            },
        }

    async def alerts(self):
        return {
            "status": "success",
            "data": {
                "alerts": [
                    {
                        "labels": {"alertname": "HighCpuLoad", "severity": "warning"},
                        "state": "firing",
                        "annotations": {"summary": "CPU 使用率高于 80%"},
                        "activeAt": "2026-11-01T03:00:00Z",
                    }
                ]
            },
        }


async def test_query_metrics_returns_slim_series():
    tool = QueryMetricsTool(client=FakePrometheusClient(series_count=3))
    result = await tool.run(promql="node_cpu_seconds_total")

    assert result.ok
    assert result.data["series_count"] == 3
    assert result.data["returned"] == 3
    assert result.truncated is False
    # 只保留白名单标签
    assert set(result.data["series"][0]["metric"]) <= {"__name__", "instance", "job"}


async def test_query_metrics_truncates_large_result():
    tool = QueryMetricsTool(client=FakePrometheusClient(series_count=42))
    result = await tool.run(promql="x", max_series=5)

    assert result.ok
    assert result.data["series_count"] == 42
    assert result.data["returned"] == 5
    assert result.truncated is True


async def test_query_metrics_degrades_on_error():
    tool = QueryMetricsTool(client=FakePrometheusClient(fail=True))
    result = await tool.run(promql="x")

    assert result.ok is False
    assert "connection refused" in result.error
    # 关键：异常不往上抛，agent 能拿到结构化失败继续决策
    assert result.latency_ms >= 0


async def test_get_targets_marks_down():
    tool = GetTargetsTool(client=FakePrometheusClient())
    result = await tool.run()

    assert result.ok
    assert result.data["total"] == 2
    assert result.data["down"] == 1


async def test_get_alerts():
    tool = GetAlertsTool(client=FakePrometheusClient())
    result = await tool.run()

    assert result.ok
    assert result.data["count"] == 1
    assert result.data["alerts"][0]["name"] == "HighCpuLoad"


def test_tool_schema_shape():
    schema = QueryMetricsTool(client=FakePrometheusClient()).schema()
    assert schema["type"] == "function"
    fn = schema["function"]
    assert fn["name"] == "query_metrics"
    assert "promql" in fn["parameters"]["properties"]
    assert fn["parameters"]["required"] == ["promql"]


def test_registry_register_and_duplicate():
    reg = ToolRegistry().register(QueryMetricsTool(client=FakePrometheusClient()))
    assert reg.names() == ["query_metrics"]

    with pytest.raises(ValueError, match="重名"):
        reg.register(QueryMetricsTool(client=FakePrometheusClient()))


def test_registry_unknown_tool():
    reg = ToolRegistry()
    with pytest.raises(KeyError):
        reg.get("nope")


async def test_registry_call_dispatch():
    reg = ToolRegistry().register(GetAlertsTool(client=FakePrometheusClient()))
    result = await reg.call("get_alerts", {})
    assert result.ok and result.data["count"] == 1


def test_default_registry_has_all_tools():
    reg = build_default_registry()
    assert set(reg.names()) == {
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
    # 每个都要有可用的 schema，否则模型看不到
    for schema in reg.schemas():
        assert schema["function"]["description"]


async def test_docker_tool_degrades_when_docker_missing(monkeypatch):
    """本机/容器里没有 docker 时，应该是结构化失败而不是崩溃。"""

    async def fake_run_cmd(args, timeout_s=20.0):
        return 127, "", "docker: command not found"

    monkeypatch.setattr("tools.docker_tools._run_cmd", fake_run_cmd)
    result = await ListContainersTool().run()

    assert result.ok is False
    assert "docker" in result.error.lower()


async def test_list_containers_exposes_stopped_container_names(monkeypatch):
    rows = [
        {"Names": "ms-orders", "State": "running", "Status": "Up", "Image": "python", "Ports": ""},
        {"Names": "ms-redis", "State": "exited", "Status": "Exited (0)", "Image": "redis", "Ports": ""},
    ]
    sample = "\n".join(json.dumps(row) for row in rows)

    async def fake_run_cmd(args, timeout_s=20.0):
        return 0, sample, ""

    monkeypatch.setattr("tools.docker_tools._run_cmd", fake_run_cmd)
    result = await ListContainersTool().run(include_stopped=True)

    assert result.data["not_running"] == 1
    assert result.data["not_running_names"] == ["ms-redis"]


async def test_list_processes_parses_ps_output(monkeypatch):
    sample = (
        "    PID %CPU %MEM     ELAPSED COMMAND COMMAND\n"
        "   1234 98.5  2.1       00:30 stress-ng stress-ng --cpu 2 --timeout 120s\n"
        "    456  1.2 10.0    1-02:03:04 python /root/aiops/.venv/bin/uvicorn app.main:app\n"
        "      1  0.0  0.4       10:00:00 systemd /sbin/init\n"
    )

    async def fake_ps(sort_key, limit, timeout_s=10.0):
        return sample.splitlines()

    monkeypatch.setattr("tools.system_tools._ps", fake_ps)
    result = await ListProcessesTool().run(sort_by="cpu", limit=5)

    assert result.ok
    procs = result.data["processes"]
    assert procs[0]["name"] == "stress-ng"
    assert procs[0]["cpu_percent"] == 98.5
    assert "stress-ng --cpu 2" in procs[0]["cmd"]
    assert result.data["sorted_by"] == "cpu"


async def test_list_processes_degrades_on_error(monkeypatch):
    async def boom(sort_key, limit, timeout_s=10.0):
        raise RuntimeError("ps: command not found")

    monkeypatch.setattr("tools.system_tools._ps", boom)
    result = await ListProcessesTool().run()
    assert result.ok is False
    assert "ps" in result.error


def test_parse_size_units():
    assert parse_size("1.5G") == int(1.5 * 1024 ** 3)
    assert parse_size("512M") == 512 * 1024 ** 2
    assert parse_size("4096") == 4096
    assert parse_size("") == 0


async def test_memory_detail_parses_meminfo(monkeypatch):
    meminfo = (
        "MemTotal:        1775624 kB\n"
        "MemFree:          600000 kB\n"
        "MemAvailable:     280000 kB\n"
        "Buffers:           10000 kB\n"
        "Cached:           500000 kB\n"
        "Shmem:            750000 kB\n"
        "Slab:              50000 kB\n"
        "AnonPages:        200000 kB\n"
        "SwapTotal:       2097148 kB\n"
        "SwapFree:        2097148 kB\n"
    )
    shm_df = (
        "Filesystem      Size  Used Avail Use% Mounted on\n"
        "tmpfs           869M  750M  119M  87% /dev/shm\n"
    )

    async def fake_run(args, timeout_s=20.0):
        if args and args[0] == "cat":
            return 0, meminfo
        return 0, shm_df

    monkeypatch.setattr("tools.host_detail_tools._run", fake_run)
    result = await MemoryDetailTool().run()

    assert result.ok
    d = result.data
    assert d["total_mb"] == pytest.approx(1734.0, abs=1)
    assert d["breakdown"]["shmem_tmpfs_mb"] == pytest.approx(732.4, abs=1)
    assert d["dev_shm"]["use_percent"] == "87%"
    # tmpfs 占得最多，应该被识别为主导消费者
    assert d["dominant_consumer"] == "shmem_tmpfs_mb"


async def test_check_disk_usage_sorts_dirs(monkeypatch):
    df = "Filesystem      Size  Used Avail Use% Mounted on\n/dev/vda3        40G   12G   26G  32% /\n"
    du_top = "1.5G\t/var\n8.2G\t/tmp\n200M\t/opt\n"

    async def fake_run(args, timeout_s=20.0):
        if args[0] == "df":
            return 0, df
        if args[0] == "du":
            if "-xhd1" in args:
                return 0, du_top
            return 0, "2.0G\t/tmp\n"
        return 0, ""

    monkeypatch.setattr("tools.host_detail_tools._run", fake_run)
    result = await CheckDiskUsageTool().run()

    assert result.ok
    assert result.data["mounts"][0]["use_percent"] == "32%"
    assert result.data["top_dirs"][0]["path"] == "/tmp"
    assert result.data["top_dirs"][0]["bytes"] > result.data["top_dirs"][1]["bytes"]


async def test_cgroup_memory_tool_reads_v2_events(tmp_path):
    cg = tmp_path / "system.slice" / "drill-oom.service"
    cg.mkdir(parents=True)
    (tmp_path / "cgroup.controllers").write_text("memory\n", encoding="utf-8")
    (cg / "memory.events").write_text(
        "low 0\nhigh 0\nmax 0\noom 2\noom_kill 2\noom_group_kill 0\n",
        encoding="utf-8",
    )
    (cg / "memory.max").write_text("33554432\n", encoding="utf-8")
    (cg / "memory.current").write_text("33000000\n", encoding="utf-8")
    (cg / "memory.peak").write_text("33500000\n", encoding="utf-8")

    result = await CgroupMemoryTool(root=tmp_path)._run(unit="drill-oom")

    assert result.ok
    assert result.data["cgroup_version"] == 2
    assert result.data["oom_hit_count"] == 1
    item = result.data["items"][0]
    assert item["cgroup"] == "drill-oom.service"
    assert item["oom_kill"] == 2
    assert item["memory_max"] == 33554432
    assert item["memory_current"] == 33000000


class FakeLokiClient:
    """Loki 固定返回：两条流、共 4 行，其中 1 行超长。"""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[dict] = []

    async def query_range(self, query: str, minutes: int = 15, limit: int = 100, direction: str = "backward"):
        if self.fail:
            raise RuntimeError("connect timeout")
        self.calls.append({"query": query, "minutes": minutes, "limit": limit})
        long_line = "E" * 2000
        return {
            "status": "success",
            "data": {
                "resultType": "streams",
                "result": [
                    {
                        "stream": {"container": "ms-orders", "service": "svc-orders", "stream": "stderr"},
                        "values": [
                            ["1762000000000000000", "order 123 created"],
                            ["1762000060000000000", long_line],
                        ],
                    },
                    {
                        "stream": {"container": "ms-carts", "service": "svc-carts", "stream": "stdout"},
                        "values": [
                            ["1762000030000000000", "redis timeout error"],
                            ["1762000090000000000", "retry ok"],
                        ],
                    },
                ],
            },
        }


async def test_query_logs_compresses_and_truncates():
    from tools.loki import QueryLogsTool

    client = FakeLokiClient()
    result = await QueryLogsTool(client=client).run(query='{container=~".+"}', minutes=10, limit=50)

    assert result.ok
    assert result.data["streams"] == 2
    assert result.data["matched_lines"] == 4
    # 单行超长被截断，避免上下文被一条栈信息吃光
    assert any("…(截断)" in row["line"] for row in result.data["logs"])
    assert all(len(row["line"]) <= 420 for row in result.data["logs"])
    # 只透出约定的标签，不把 Loki 内部标签全带出来
    assert set(result.data["logs"][0]["labels"]) <= {"container", "service", "stream", "project"}
    assert client.calls[0]["minutes"] == 10


async def test_query_logs_keyword_filter():
    from tools.loki import QueryLogsTool

    result = await QueryLogsTool(client=FakeLokiClient()).run(query="{service=\"svc-carts\"}", keyword="ERROR")
    assert result.ok
    # 关键字过滤：只剩含 error 的那行（大小写不敏感）
    assert result.data["returned"] == 1
    assert "redis timeout" in result.data["logs"][0]["line"]


async def test_query_logs_degrades_on_error():
    from tools.loki import QueryLogsTool

    result = await QueryLogsTool(client=FakeLokiClient(fail=True)).run(query="{container=\"x\"}")
    assert result.ok is False
    assert "connect timeout" in result.error
