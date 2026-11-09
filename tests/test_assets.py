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
        assert {p.name for p in paths} == {"hosts.json", "services.json"}
        data = json.loads((tmp_path / "hosts.json").read_text(encoding="utf-8"))
        assert isinstance(data, list) and data


class TestAPI:
    @pytest.fixture(scope="class")
    def client(self):
        return TestClient(create_app())

    def test_list(self, client):
        r = client.get("/api/assets")
        assert r.status_code == 200
        d = r.json()
        assert d["summary"]["assets"] == 2
        assert d["summary"]["services"] == 5

    def test_get_asset_with_services(self, client):
        # 服务跑在 lab VM 上；云主机只做只读纳管
        r = client.get("/api/assets/host-vm-01")
        assert r.status_code == 200
        d = r.json()
        assert d["asset_id"] == "host-vm-01"
        assert any(s["service_id"] == "svc-carts" for s in d["services"])

    def test_get_service(self, client):
        r = client.get("/api/assets/services/svc-orders")
        assert r.status_code == 200
        assert r.json()["depends_on"] == ["svc-carts", "svc-redis"]

    def test_unknown_returns_404(self, client):
        assert client.get("/api/assets/host-zzz").status_code == 404
        assert client.get("/api/assets/services/svc-zzz").status_code == 404

    def test_file_sd_endpoint(self, client):
        r = client.get("/api/assets/file-sd")
        assert r.status_code == 200
        d = r.json()
        assert len(d["hosts"]) == 2 and len(d["services"]) >= 4
