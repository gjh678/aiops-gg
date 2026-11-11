# -*- coding: utf-8 -*-
"""服务器一键接入：生成 token、注册、重建 file_sd、token 单次有效。"""

from __future__ import annotations

import json

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import create_app


def _write_assets(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "version": 1,
        "assets": [{
            "asset_id": "host-existing",
            "hostname": "existing",
            "mgmt_ip": "10.0.0.1",
            "env": "lab",
            "site": "s1",
            "owner": "tester",
        }],
        "services": [],
    }), encoding="utf-8")


def test_onboarding_register_and_script(tmp_path, monkeypatch):
    assets = tmp_path / "assets.json"
    _write_assets(assets)
    monkeypatch.setenv("ASSETS_PATH", str(assets))
    monkeypatch.setenv("FILE_SD_DIR", str(tmp_path / "targets"))
    monkeypatch.setenv("ONBOARDING_DB_PATH", str(tmp_path / "onboarding.db"))
    monkeypatch.setenv("ACCESS_TOKEN", "")
    get_settings.cache_clear()

    from app.api.asset_routes import reset_registry
    reset_registry()
    client = TestClient(create_app())

    r = client.post("/api/assets/onboarding", json={
        "asset_id": "host-new-01",
        "hostname": "new-server",
        "mgmt_ip": "10.0.0.2",
        "env": "lab",
        "site": "s1",
        "exporter_port": 9100,
        "exporter_target": "10.0.0.2:19100",
        "kind": "host",
    })
    assert r.status_code == 201, r.text
    body = r.json()
    token = body["onboarding"]["token"]
    assert token and body["command"]
    assert "--exporter-target 10.0.0.2:19100" in body["command"]

    script = client.get("/api/assets/onboard-script")
    assert script.status_code == 200
    assert "node_exporter" in script.text

    reg = client.post("/api/assets/register", json={
        "token": token,
        "asset_id": "host-new-01",
        "mgmt_ip": "10.0.0.2",
        "exporter_target": "10.0.0.2:9100",
        "node_exporter_version": "1.8.2",
    })
    assert reg.status_code == 200, reg.text
    assert reg.json()["status"] == "active"
    saved = json.loads(assets.read_text(encoding="utf-8"))
    new_asset = next(a for a in saved["assets"] if a["asset_id"] == "host-new-01")
    # 注册回传不能覆盖创建时明确指定的 NAT/frp 目标
    assert new_asset["exporter_target"] == "10.0.0.2:19100"
    hosts = json.loads((tmp_path / "targets" / "hosts.json").read_text(encoding="utf-8"))
    assert any(row["labels"]["asset_id"] == "host-new-01" for row in hosts)

    # 一次性 token 不能被复用
    again = client.post("/api/assets/register", json={
        "token": token,
        "asset_id": "host-new-01",
        "exporter_target": "10.0.0.2:9100",
    })
    assert again.status_code == 401

    get_settings.cache_clear()


def test_empty_assets_is_first_run(tmp_path, monkeypatch):
    assets = tmp_path / "empty-assets.json"
    assets.write_text(json.dumps({"version": 1, "assets": [], "services": []}), encoding="utf-8")
    monkeypatch.setenv("ASSETS_PATH", str(assets))
    monkeypatch.setenv("FILE_SD_DIR", str(tmp_path / "targets"))
    monkeypatch.setenv("ONBOARDING_DB_PATH", str(tmp_path / "onboarding-empty.db"))
    monkeypatch.setenv("ACCESS_TOKEN", "")
    get_settings.cache_clear()

    from app.api.asset_routes import reset_registry
    reset_registry()
    client = TestClient(create_app())
    status = client.get("/api/assets/status")
    assert status.status_code == 200, status.text
    assert status.json()["first_run"] is True
    assert status.json()["assets_count"] == 0
    get_settings.cache_clear()
