# -*- coding: utf-8 -*-
"""W1 资产契约：校验规则、依赖环、file_sd 渲染与 HTTP 接口。"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.assets import AssetError, Registry, seed_registry
from app.main import create_app


def _data(**over):
    base = {
        "assets": [
            {"asset_id": "host-a", "hostname": "a", "mgmt_ip": "10.0.0.1",
             "env": "lab", "site": "s1"},
            {"asset_id": "host-b", "hostname": "b", "mgmt_ip": "10.0.0.2",
             "env": "lab", "site": "s1"},
        ],
        "services": [
            {"service_id": "svc-a", "name": "a", "asset_id": "host-a", "port": 8001},
            {"service_id": "svc-b", "name": "b", "asset_id": "host-b", "port": 8002,
             "depends_on": ["svc-a"]},
        ],
    }
    base.update(over)
    return base


class TestValidation:
    def test_empty_assets_allowed_for_first_run(self):
        # 新用户第一次启动没有资产，不能把空目录当错误。
        reg = Registry.from_dict({"assets": [], "services": []})
        assert reg.summary()["assets"] == 0
        assert reg.host_targets() == []

    def test_seed_ok(self):
        reg = seed_registry()
        assert reg.summary()["assets"] == 2
        assert reg.summary()["services"] == 5

    def test_duplicate_asset_id(self):
        d = _data()
        d["assets"].append(dict(d["assets"][0], hostname="dup"))
        with pytest.raises(AssetError) as ei:
            Registry.from_dict(d)
        assert "asset_id 重复" in str(ei.value)

    def test_unknown_asset_reference(self):
        d = _data()
        d["services"][0]["asset_id"] = "host-zzz"
        with pytest.raises(AssetError) as ei:
            Registry.from_dict(d)
        assert "不存在的 asset_id" in str(ei.value)

    def test_bad_env_and_ip(self):
        d = _data()
        d["assets"][0]["env"] = "production"
        d["assets"][0]["mgmt_ip"] = "999.1.1.1"
        with pytest.raises(AssetError) as ei:
            Registry.from_dict(d)
        msg = str(ei.value)
        assert "env 必须是" in msg and "mgmt_ip" in msg

    def test_reserved_label_rejected(self):
        d = _data()
        d["assets"][0]["labels"] = {"asset_id": "hacked"}
        with pytest.raises(AssetError) as ei:
            Registry.from_dict(d)
        assert "保留键" in str(ei.value)

    def test_dependency_cycle(self):
        d = _data()
        d["services"][0]["depends_on"] = ["svc-b"]
        with pytest.raises(AssetError) as ei:
            Registry.from_dict(d)
        assert "环" in str(ei.value)

    def test_self_dependency(self):
        d = _data()
        d["services"][0]["depends_on"] = ["svc-a"]
        with pytest.raises(AssetError) as ei:
            Registry.from_dict(d)
        assert "不能依赖自己" in str(ei.value)

    def test_runtime_type_rejects_unsupported_and_missing_id(self):
        d = _data()
        d["services"][0]["runtime_type"] = "kubernetes"
        with pytest.raises(AssetError, match="runtime_type"):
            Registry.from_dict(d)
        d["services"][0]["runtime_type"] = "systemd"
        with pytest.raises(AssetError, match="runtime_id"):
            Registry.from_dict(d)

    def test_runtime_identity_round_trips(self):
        d = _data()
        d["services"][0].update(runtime_type="systemd", runtime_id="slow-probe.service")
        service = Registry.from_dict(d).get_service("svc-a")
        assert service.to_dict()["runtime_type"] == "systemd"
        assert service.to_dict()["runtime_id"] == "slow-probe.service"
        assert service.asset_id == "host-a"

    def test_missing_required_field(self):
        d = _data()
        del d["assets"][0]["site"]
        with pytest.raises(AssetError) as ei:
            Registry.from_dict(d)
        assert "缺少字段" in str(ei.value)


class TestFileSD:
    def test_host_targets_labels(self):
        reg = seed_registry()
        rows = reg.host_targets()
        assert len(rows) == 2
        row = next(r for r in rows if r["labels"]["asset_id"] == "host-cloud-01")
        assert row["targets"] == ["47.99.2.222:9100"]
        assert row["labels"]["env"] == "prod"
        assert row["labels"]["site"] == "aliyun-hz"

    def test_service_targets(self):
        reg = seed_registry()
        rows = reg.service_targets()
        row = next(r for r in rows if r["labels"]["service"] == "svc-carts")
        assert row["targets"] == ["47.99.2.222:8082"]
        assert row["labels"]["asset_id"] == "host-cloud-01"

    def test_write_file_sd(self, tmp_path):
        reg = seed_registry()
        paths = reg.write_file_sd(tmp_path)
        assert {p.name for p in paths} == {
            "hosts.json", "services.json", "snmp.json",
            "probes-icmp.json", "probes-tcp.json",
        }
        data = json.loads((tmp_path / "hosts.json").read_text(encoding="utf-8"))
        assert isinstance(data, list) and data


class TestNetworkDevice:
    """网络设备没有 node-exporter，只有 SNMP，渲染路径必须完全分开。"""

    def _reg(self):
        d = _data()
        d["assets"].append({
            "asset_id": "net-sw-01", "hostname": "sw", "mgmt_ip": "10.0.9.1",
            "env": "lab", "site": "s1", "kind": "network",
            "snmp_target": "10.0.9.1:161", "labels": {"device_role": "access-switch"},
        })
        return Registry.from_dict(d)

    def test_network_not_in_host_targets(self):
        reg = self._reg()
        assert {r["labels"]["asset_id"] for r in reg.host_targets()} == {"host-a", "host-b"}

    def test_snmp_targets_render(self):
        reg = self._reg()
        rows = reg.snmp_targets()
        assert len(rows) == 1
        assert rows[0]["targets"] == ["10.0.9.1:161"]
        assert rows[0]["labels"]["kind"] == "network"
        assert rows[0]["labels"]["snmp_module"] == "if_mib"
        assert rows[0]["labels"]["device_role"] == "access-switch"

    def test_snmp_target_defaults_to_161(self):
        d = _data()
        d["assets"].append({"asset_id": "net-sw-02", "hostname": "sw2", "mgmt_ip": "10.0.9.2",
                            "env": "lab", "site": "s1", "kind": "network"})
        reg = Registry.from_dict(d)
        assert reg.snmp_targets()[0]["targets"] == ["10.0.9.2:161"]

    def test_bad_kind_rejected(self):
        d = _data()
        d["assets"][0]["kind"] = "switch"
        with pytest.raises(AssetError) as ei:
            Registry.from_dict(d)
        assert "kind 必须是" in str(ei.value)

    def test_probe_targets_cover_hosts_and_services(self):
        reg = self._reg()
        icmp = reg.probe_icmp_targets()
        assert {r["targets"][0] for r in icmp} == {"10.0.0.1", "10.0.0.2", "10.0.9.1"}
        tcp = reg.probe_tcp_targets()
        assert {r["targets"][0] for r in tcp} == {"10.0.0.1:8001", "10.0.0.2:8002"}

    def test_zero_port_service_not_probed(self):
        # redis 这类没有 /metrics 也没有端口发布的服务，探了只会产生假告警
        d = _data()
        d["services"].append({"service_id": "svc-noport", "name": "noport",
                              "asset_id": "host-a", "port": 0})
        reg = Registry.from_dict(d)
        assert all(r["labels"]["service"] != "svc-noport" for r in reg.probe_tcp_targets())


class TestAPI:
    @pytest.fixture(scope="class")
    def client(self):
        return TestClient(create_app())

    def test_list(self, client):
        r = client.get("/api/assets")
        assert r.status_code == 200
        d = r.json()
        # 2 台主机 + 1 台模拟网络设备
        assert d["summary"]["assets"] == 3
        assert d["summary"]["by_kind"] == {"host": 2, "network": 1}
        assert d["summary"]["services"] == 5

    def test_get_asset_with_services(self, client):
        # 微服务实际跑在云主机上；lab VM 只保留为历史资产
        r = client.get("/api/assets/host-cloud-01")
        assert r.status_code == 200
        d = r.json()
        assert d["asset_id"] == "host-cloud-01"
        assert any(s["service_id"] == "svc-carts" for s in d["services"])

    def test_get_service(self, client):
        r = client.get("/api/assets/services/svc-orders")
        assert r.status_code == 200
        assert r.json()["depends_on"] == ["svc-carts", "svc-catalogue", "svc-redis"]

    def test_unknown_returns_404(self, client):
        assert client.get("/api/assets/host-zzz").status_code == 404
        assert client.get("/api/assets/services/svc-zzz").status_code == 404

    def test_file_sd_endpoint(self, client):
        r = client.get("/api/assets/file-sd")
        assert r.status_code == 200
        d = r.json()
        assert len(d["hosts"]) == 2 and len(d["services"]) >= 4
        # 网络设备只出现在 snmp 目标里，不进 hosts
        assert [row["labels"]["asset_id"] for row in d["snmp"]] == ["net-sw-01"]
        assert all(row["labels"]["kind"] == "network" for row in d["snmp"])
        assert len(d["probes_icmp"]) == 3
