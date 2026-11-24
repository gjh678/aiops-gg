# -*- coding: utf-8 -*-
"""多资产契约（W1）。

唯一事实源：``ops/assets/assets.json``。
- ``asset_id`` 不可变：主机改名/换 IP 不影响历史工单；
- 服务通过 ``asset_id`` 挂到主机，通过 ``service_id`` 被工单引用；
- 目标发现交给 file_sd：本模块渲染 JSON，Prometheus 只读文件，禁止手工维护
  static_configs（否则多主机场景必然串线）。

标签契约（所有目标必须带）：``asset_id`` / ``env`` / ``site``；
服务目标额外带 ``service``。保留标签不允许在 labels 里覆盖。

三类采集面（各自渲染独立的 file_sd 文件，互不串线）：

| 渲染器 | 文件 | 抓取器 | 适用资产 |
|---|---|---|---|
| ``host_targets`` | hosts.json | node-exporter | kind=host |
| ``snmp_targets`` | snmp.json | snmp_exporter | kind=network |
| ``probe_icmp_targets`` | probes-icmp.json | blackbox_exporter(icmp) | 全部资产的管理地址 |
| ``probe_tcp_targets`` | probes-tcp.json | blackbox_exporter(tcp_connect) | 有端口的服务 |
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")
ENVS = {"prod", "staging", "lab"}
KINDS = {"host", "network"}
RESERVED_LABELS = {"job", "instance", "asset_id", "service", "env", "site", "hostname", "kind"}
_WRITE_LOCK = threading.Lock()
HOST_PORT_RE = re.compile(r"^(?:[A-Za-z0-9_.-]+|\[[0-9A-Fa-f:]+\]):\d{1,5}$")


class AssetError(ValueError):
    """资产目录不合法；message 里带全部错误，便于一次改完。"""


def validate_exporter_target(value: str, asset_id: str) -> None:
    """限制 file_sd 目标为 host:port，避免写入任意字符串污染 Prometheus。"""
    value = (value or "").strip()
    if not value:
        return
    if not HOST_PORT_RE.fullmatch(value):
        raise AssetError(f"{asset_id}: exporter_target 必须是 host:port，实际 {value!r}")
    port = int(value.rsplit(":", 1)[1])
    if not 1 <= port <= 65535:
        raise AssetError(f"{asset_id}: exporter_target 端口非法：{port}")


def append_asset(
    path: str | Path,
    asset: dict[str, Any],
    services: list[dict[str, Any]] | None = None,
) -> "Registry":
    """原子追加一台资产；校验通过后才落盘，并保留 services。"""
    p = Path(path)
    with _WRITE_LOCK:
        if not p.is_file():
            raise AssetError(f"资产目录不存在：{p}")
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise AssetError(f"资产目录读取失败：{exc}") from exc
        if not isinstance(data, dict):
            raise AssetError("资产目录必须是 JSON 对象")

        asset_id = str(asset.get("asset_id") or "")
        if any(str(item.get("asset_id")) == asset_id for item in data.get("assets", [])):
            raise AssetError(f"asset_id 已存在：{asset_id}")
        validate_exporter_target(str(asset.get("exporter_target") or ""), asset_id)

        data.setdefault("assets", []).append(asset)
        if services:
            data.setdefault("services", []).extend(services)
        reg = Registry.from_dict(data)

        p.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{p.name}.", dir=p.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.replace(tmp, p)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return reg


@dataclass(frozen=True)
class Asset:
    asset_id: str
    hostname: str
    mgmt_ip: str
    env: str
    site: str
    owner: str = ""
    platform: str = "linux"
    exporter_port: int = 9100
    # 抓取地址覆盖：mgmt_ip 是管理地址，exporter 可能只监听内网/容器名/隧道
    exporter_target: str = ""
    # 资产类型：host=可装 node-exporter 的主机；network=只能用 SNMP 采的网络设备
    kind: str = "host"
    # 网络设备：SNMP 地址（留空则用 mgmt_ip:161）与 snmp_exporter 模块名
    snmp_target: str = ""
    snmp_module: str = "if_mib"
    maintenance_window: str = ""
    labels: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id, "hostname": self.hostname,
            "mgmt_ip": self.mgmt_ip, "env": self.env, "site": self.site,
            "owner": self.owner, "platform": self.platform,
            "exporter_port": self.exporter_port,
            "exporter_target": self.exporter_target,
            "kind": self.kind, "snmp_target": self.snmp_target,
            "snmp_module": self.snmp_module,
            "maintenance_window": self.maintenance_window,
            "labels": dict(self.labels),
        }


@dataclass(frozen=True)
class Service:
    service_id: str
    name: str
    asset_id: str
    port: int = 0
    depends_on: tuple[str, ...] = ()
    metrics_path: str = "/metrics"
    # 抓取地址覆盖：容器 DNS（同网络）或隧道，默认 asset IP:port
    metrics_target: str = ""
    runtime_type: str = "unknown"
    runtime_id: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "service_id": self.service_id, "name": self.name,
            "asset_id": self.asset_id, "port": self.port,
            "depends_on": list(self.depends_on),
            "metrics_path": self.metrics_path,
            "metrics_target": self.metrics_target,
            "runtime_type": self.runtime_type, "runtime_id": self.runtime_id,
        }


@dataclass
class Registry:
    assets: list[Asset]
    services: list[Service]

    # ---------- 加载与校验 ----------
    @classmethod
    def load(cls, path: str | Path) -> "Registry":
        p = Path(path)
        if not p.exists():
            raise AssetError(f"资产目录不存在：{p}")
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise AssetError(f"资产目录不是合法 JSON：{exc}") from exc
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Registry":
        reg = cls(assets=[], services=[])
        errors: list[str] = []

        raw_assets = data.get("assets")
        raw_services = data.get("services", [])
        # 新用户首次启动允许空资产目录：先展示接入引导，而不是直接 500。
        if not isinstance(raw_assets, list):
            raise AssetError("assets 必须是数组")
        if not isinstance(raw_services, list):
            raise AssetError("services 必须是数组")

        for i, item in enumerate(raw_assets):
            if not isinstance(item, dict):
                errors.append(f"assets[{i}] 不是对象")
                continue
            missing = [k for k in ("asset_id", "hostname", "mgmt_ip", "env", "site") if not item.get(k)]
            if missing:
                errors.append(f"assets[{i}] 缺少字段：{', '.join(missing)}")
                continue
            aid = str(item["asset_id"])
            if not ID_RE.fullmatch(aid):
                errors.append(f"asset_id 不合法：{aid}（小写字母/数字/连字符，3-64 位）")
                continue
            if item["env"] not in ENVS:
                errors.append(f"{aid}: env 必须是 {sorted(ENVS)} 之一")
            try:
                ipaddress.ip_address(str(item["mgmt_ip"]))
            except ValueError:
                errors.append(f"{aid}: mgmt_ip 不是合法 IP：{item['mgmt_ip']}")
            labels = item.get("labels") or {}
            if not isinstance(labels, dict):
                errors.append(f"{aid}: labels 必须是对象")
                labels = {}
            bad = RESERVED_LABELS & set(labels)
            if bad:
                errors.append(f"{aid}: labels 不能覆盖保留键 {sorted(bad)}")
            port = item.get("exporter_port", 9100)
            if not isinstance(port, int) or not 1 <= port <= 65535:
                errors.append(f"{aid}: exporter_port 非法：{port}")
                port = 9100
            kind = str(item.get("kind", "host"))
            if kind not in KINDS:
                errors.append(f"{aid}: kind 必须是 {sorted(KINDS)} 之一")
                kind = "host"
            snmp_target = str(item.get("snmp_target", ""))
            if kind == "network":
                # 网络设备必须有可达的 SNMP 地址；否则渲染出的目标永远 up=0（假告警源）
                target = snmp_target or f"{item['mgmt_ip']}:161"
                host_part, _, port_part = target.rpartition(":")
                if not host_part or not port_part.isdigit():
                    errors.append(f"{aid}: snmp_target 需为 host:port，实际 {target}")
            module = str(item.get("snmp_module", "if_mib"))
            if not ID_RE.fullmatch(module.replace("_", "-")):
                errors.append(f"{aid}: snmp_module 不合法：{module}")
            reg.assets.append(Asset(
                asset_id=aid, hostname=str(item["hostname"]),
                mgmt_ip=str(item["mgmt_ip"]), env=str(item["env"]),
                site=str(item["site"]), owner=str(item.get("owner", "")),
                platform=str(item.get("platform", "linux")),
                exporter_port=port, exporter_target=str(item.get("exporter_target", "")),
                kind=kind, snmp_target=snmp_target, snmp_module=module,
                maintenance_window=str(item.get("maintenance_window", "")),
                labels={str(k): str(v) for k, v in labels.items()},
            ))

        for i, item in enumerate(raw_services):
            if not isinstance(item, dict):
                errors.append(f"services[{i}] 不是对象")
                continue
            missing = [k for k in ("service_id", "name", "asset_id") if not item.get(k)]
            if missing:
                errors.append(f"services[{i}] 缺少字段：{', '.join(missing)}")
                continue
            sid = str(item["service_id"])
            if not ID_RE.fullmatch(sid):
                errors.append(f"service_id 不合法：{sid}")
                continue
            deps = item.get("depends_on") or []
            if not isinstance(deps, list) or not all(isinstance(d, str) for d in deps):
                errors.append(f"{sid}: depends_on 必须是字符串数组")
                deps = []
            port = item.get("port", 0)
            if not isinstance(port, int) or not 0 <= port <= 65535:
                errors.append(f"{sid}: port 非法：{port}")
                port = 0
            runtime_type = str(item.get("runtime_type", "unknown"))
            runtime_id = str(item.get("runtime_id", ""))
            if runtime_type not in {"docker", "systemd", "unknown"}:
                errors.append(f"{sid}: runtime_type 非法：{runtime_type}")
            if runtime_type != "unknown" and not runtime_id:
                errors.append(f"{sid}: 已知 runtime_type 必须提供 runtime_id")
            reg.services.append(Service(
                service_id=sid, name=str(item["name"]), asset_id=str(item["asset_id"]),
                port=port, depends_on=tuple(deps),
                metrics_path=str(item.get("metrics_path", "/metrics")),
                metrics_target=str(item.get("metrics_target", "")),
                runtime_type=runtime_type, runtime_id=runtime_id,
            ))

        errors.extend(reg._structural_errors())
        if errors:
            raise AssetError("；".join(errors))
        return reg

    def _structural_errors(self) -> list[str]:
        errors: list[str] = []
        asset_ids = [a.asset_id for a in self.assets]
        dup_assets = {x for x in asset_ids if asset_ids.count(x) > 1}
        if dup_assets:
            errors.append(f"asset_id 重复：{sorted(dup_assets)}")

        service_ids = [s.service_id for s in self.services]
        dup_services = {x for x in service_ids if service_ids.count(x) > 1}
        if dup_services:
            errors.append(f"service_id 重复：{sorted(dup_services)}")

        known_assets = set(asset_ids)
        known_services = set(service_ids)
        for s in self.services:
            if s.asset_id not in known_assets:
                errors.append(f"{s.service_id}: 引用了不存在的 asset_id={s.asset_id}")
            for dep in s.depends_on:
                if dep == s.service_id:
                    errors.append(f"{s.service_id}: 不能依赖自己")
                elif dep not in known_services:
                    errors.append(f"{s.service_id}: 依赖不存在：{dep}")
        errors.extend(self._cycle_errors())
        return errors

    def _cycle_errors(self) -> list[str]:
        graph = {s.service_id: [d for d in s.depends_on if d in {x.service_id for x in self.services}]
                 for s in self.services}
        state: dict[str, int] = {}
        cycles: list[str] = []

        def dfs(node: str, stack: list[str]) -> None:
            state[node] = 1
            for nxt in graph.get(node, []):
                if state.get(nxt) == 1:
                    cycles.append(" -> ".join(stack + [node, nxt]))
                elif state.get(nxt, 0) == 0:
                    dfs(nxt, stack + [node])
            state[node] = 2

        for node in graph:
            if state.get(node, 0) == 0:
                dfs(node, [])
        return [f"服务依赖存在环：{c}" for c in cycles[:3]]

    # ---------- 查询 ----------
    def get_asset(self, asset_id: str) -> Asset | None:
        return next((a for a in self.assets if a.asset_id == asset_id), None)

    def get_service(self, service_id: str) -> Service | None:
        return next((s for s in self.services if s.service_id == service_id), None)

    def services_of(self, asset_id: str) -> list[Service]:
        return [s for s in self.services if s.asset_id == asset_id]

    def summary(self) -> dict[str, Any]:
        by_env: dict[str, int] = {}
        by_kind: dict[str, int] = {}
        for a in self.assets:
            by_env[a.env] = by_env.get(a.env, 0) + 1
            by_kind[a.kind] = by_kind.get(a.kind, 0) + 1
        return {
            "assets": len(self.assets), "services": len(self.services),
            "by_env": by_env, "by_kind": by_kind,
        }

    # ---------- file_sd 渲染 ----------
    def host_targets(self) -> list[dict[str, Any]]:
        out = []
        for a in self.assets:
            if a.kind != "host":
                continue  # 网络设备没有 node-exporter，绝不渲染成主机目标
            labels = {"asset_id": a.asset_id, "hostname": a.hostname,
                      "env": a.env, "site": a.site, "kind": a.kind, **a.labels}
            target = a.exporter_target or f"{a.mgmt_ip}:{a.exporter_port}"
            out.append({"targets": [target], "labels": labels})
        return out

    def service_targets(self) -> list[dict[str, Any]]:
        out = []
        for s in self.services:
            asset = self.get_asset(s.asset_id)
            if not asset or not s.port:
                continue
            labels = {"asset_id": asset.asset_id, "service": s.service_id,
                      "env": asset.env, "site": asset.site}
            target = s.metrics_target or f"{asset.mgmt_ip}:{s.port}"
            out.append({"targets": [target], "labels": labels})
        return out

    def snmp_targets(self) -> list[dict[str, Any]]:
        """网络设备：目标地址是设备本身，``__address__`` 由 prometheus 重写成 snmp_exporter。"""
        out = []
        for a in self.assets:
            if a.kind != "network":
                continue
            labels = {"asset_id": a.asset_id, "hostname": a.hostname,
                      "env": a.env, "site": a.site, "kind": a.kind,
                      "snmp_module": a.snmp_module, **a.labels}
            out.append({"targets": [a.snmp_target or f"{a.mgmt_ip}:161"], "labels": labels})
        return out

    def probe_icmp_targets(self) -> list[dict[str, Any]]:
        """所有资产的管理地址做 ICMP 探测：主机失联与网络设备失联用同一口径判定。"""
        out = []
        for a in self.assets:
            labels = {"asset_id": a.asset_id, "hostname": a.hostname,
                      "env": a.env, "site": a.site, "kind": a.kind,
                      "probe": "icmp", **a.labels}
            out.append({"targets": [a.mgmt_ip], "labels": labels})
        return out

    def probe_tcp_targets(self) -> list[dict[str, Any]]:
        """服务端口探测：port=0 的服务跳过（无监听端口，探了只会产生假告警）。"""
        out = []
        for s in self.services:
            asset = self.get_asset(s.asset_id)
            if not asset or not s.port:
                continue
            target = s.metrics_target or f"{asset.mgmt_ip}:{s.port}"
            labels = {"asset_id": asset.asset_id, "service": s.service_id,
                      "env": asset.env, "site": asset.site, "probe": "tcp"}
            out.append({"targets": [target], "labels": labels})
        return out

    def write_file_sd(self, out_dir: str | Path) -> list[Path]:
        d = Path(out_dir)
        d.mkdir(parents=True, exist_ok=True)
        written = []
        for name, rows in (("hosts.json", self.host_targets()),
                           ("services.json", self.service_targets()),
                           ("snmp.json", self.snmp_targets()),
                           ("probes-icmp.json", self.probe_icmp_targets()),
                           ("probes-tcp.json", self.probe_tcp_targets())):
            p = d / name
            p.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
            written.append(p)
        return written


def seed_registry() -> Registry:
    """仓库自带的初始资产目录（测试与首次启动用）。"""
    return Registry.from_dict({
        "assets": [
            {"asset_id": "host-cloud-01", "hostname": "aiops-cloud", "mgmt_ip": "47.99.2.222",
             "env": "prod", "site": "aliyun-hz", "owner": "will", "platform": "linux"},
            {"asset_id": "host-vm-01", "hostname": "gjh-vm", "mgmt_ip": "192.168.1.4",
             "env": "lab", "site": "home-lab", "owner": "will", "platform": "linux"},
        ],
        "services": [
            {"service_id": "svc-frontend", "name": "frontend", "asset_id": "host-cloud-01",
             "port": 8081, "depends_on": ["svc-carts", "svc-catalogue", "svc-orders"]},
            {"service_id": "svc-carts", "name": "carts", "asset_id": "host-cloud-01",
             "port": 8082, "depends_on": ["svc-redis"]},
            {"service_id": "svc-catalogue", "name": "catalogue", "asset_id": "host-cloud-01", "port": 8083},
            {"service_id": "svc-orders", "name": "orders", "asset_id": "host-cloud-01",
             "port": 8084, "depends_on": ["svc-carts", "svc-redis"]},
            {"service_id": "svc-redis", "name": "redis", "asset_id": "host-cloud-01", "port": 6379},
        ],
    })
