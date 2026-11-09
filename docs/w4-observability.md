# W4 · 多源与网络设备（第一版）

- 日期：2026-11-09
- 验收门：G1（资产与采集）
- 资产：`host-vm-01`（lab）+ `host-cloud-01`（prod，只读纳管）
- 部署：`deploy/lab/docker-compose.yml`

## 1. 实际拓扑

```
VM 192.168.1.4 (lab)
├── prometheus 127.0.0.1:9090
├── alertmanager 127.0.0.1:9093 → host.docker.internal:8000/api/alerts/webhook (Bearer)
├── grafana 127.0.0.1:3000
├── node-exporter 9100
├── ms-frontend/carts/catalogue/orders（4 个 /metrics 服务）
└── SSH 隧道 19100 → 云主机 127.0.0.1:9100（node-exporter）

云主机 47.99.2.222 (prod)
└── node-exporter（只监听 127.0.0.1，经隧道读取，不暴露公网）
```

## 2. 抓取结果（实测）

| job | target | health | asset_id |
|---|---|---|---|
| assets-hosts | 192.168.1.4:9100 | up | host-vm-01 |
| assets-hosts | host.docker.internal:19100 | up | host-cloud-01 |
| assets-services | ms-frontend:8081 | up | host-vm-01 |
| assets-services | ms-carts:8082 | up | host-vm-01 |
| assets-services | ms-catalogue:8083 | up | host-vm-01 |
| assets-services | ms-orders:8084 | up | host-vm-01 |
| demo-unreachable | 127.0.0.1:19999 | down（故意） | host-vm-01 |

## 3. 关键修正

1. **同一主机被 static 与 file_sd 抓两遍** → 删掉 static 主机任务，主机目标只由资产台账渲染；
2. **云上 exporter 只监听 127.0.0.1** → 不开放公网，改 SSH 隧道（systemd `cloud-tunnel`），Prometheus 抓 `host.docker.internal:19100`；
3. **服务端口不发布到宿主机** → 微服务与 Prometheus 同网络，按容器 DNS 抓取；资产里用 `metrics_target` 覆盖；
4. **redis 无 /metrics** → `port=0`，不生成目标，避免假告警；
5. **Alertmanager token 不再放 query string** → `http_config.authorization` Bearer；配置文件 644 供容器读取（仅 lab VM）。

## 4. 未完成

- SNMP / 模拟网络设备（snmp_exporter + snmpd 容器）尚未接入；
- Loki / Promtail 日志链路未启用；
- 黑盒探测（ICMP/TCP）未接入；
- Grafana 仪表板未预置。
