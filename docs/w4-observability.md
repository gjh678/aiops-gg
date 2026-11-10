# W4 · 多源可观测（主机 / 网络设备 / 黑盒探测 / 日志）

- 日期：2026-11-09 首版，2026-11-10 补齐 SNMP、黑盒探测、Loki、Grafana 预置
- 验收门：G1（资产与采集）
- 资产：`host-vm-01`（lab）+ `host-cloud-01`（prod，只读纳管）+ `net-sw-01`（lab，模拟接入交换机）
- 部署：`deploy/lab/docker-compose.yml`

## 1. 实际拓扑

```
VM 192.168.1.4 (lab)
├── prometheus 127.0.0.1:9090     ← 所有采集面的唯一汇聚点
├── alertmanager 127.0.0.1:9093   → host.docker.internal:8000/api/alerts/webhook (Bearer)
├── grafana 127.0.0.1:3000        ← 数据源/仪表板随容器预置
├── node-exporter 9100
├── snmp-exporter 127.0.0.1:9116  ──┐
├── blackbox-exporter 127.0.0.1:9115 ─┼─ 都能进 lab-device 网段（172.28.0.0/24）
├── loki 127.0.0.1:3100 + promtail   │
├── ms-frontend/carts/catalogue/orders（4 个 /metrics 服务）
└── SSH 隧道 19100 → 云主机 127.0.0.1:9100（node-exporter）

net-snmpd（172.28.0.10，模拟交换机 sim-sw-01）
├── eth0 管理口 + wan0/wan1 两块 dummy 业务口（可现场 down 掉制造故障）
└── 只讲 SNMP v2c 只读 community，无 node-exporter、无业务端口

云主机 47.99.2.222 (prod)
└── node-exporter（只监听 127.0.0.1，经隧道读取，不暴露公网）
```

## 2. 抓取结果（2026-11-10 01:35 实测）

| job | target | health | asset_id | 说明 |
|---|---|---|---|---|
| assets-hosts | 192.168.1.4:9100 | up | host-vm-01 | node-exporter |
| assets-hosts | host.docker.internal:19100 | up | host-cloud-01 | 隧道只读纳管 |
| assets-services | ms-frontend:8081 | up | host-vm-01 | |
| assets-services | ms-carts:8082 | up | host-vm-01 | |
| assets-services | ms-catalogue:8083 | up | host-vm-01 | |
| assets-services | ms-orders:8084 | up | host-vm-01 | |
| assets-snmp | 172.28.0.10:161 | up | net-sw-01 | if_mib，43 个 if* 指标 |
| assets-probe-icmp | 192.168.1.4 / 47.99.2.222 / 172.28.0.10 | up | 三台资产 | blackbox icmp |
| assets-probe-tcp | ms-*:8081-8084 | up | host-vm-01 | blackbox tcp_connect |
| demo-unreachable | 127.0.0.1:19999 | down（故意） | host-vm-01 | 真实触发 InstanceDown；默认不自动开案 |

16 个目标中 15 up、1 个故意 down；`demo-unreachable` 由 `autodiagnose_skip_services` 跳过自动开案，避免常驻噪声；需要演示时把该配置置空。

## 3. 四类采集面的边界（为什么分开）

| 采集面 | 目标来源 | 抓取器 | 判定口径 |
|---|---|---|---|
| 主机指标 | `hosts.json`（仅 `kind=host`） | node-exporter | 指标是否异常 |
| 服务指标 | `services.json`（`port>0`） | 业务 `/metrics` | 服务自身指标 |
| 网络设备 | `snmp.json`（仅 `kind=network`） | snmp_exporter | ifTable / 接口状态 / 错包 |
| 黑盒探测 | `probes-icmp.json` / `probes-tcp.json` | blackbox_exporter | 通不通、多快（不含内部指标） |
| 日志 | Docker API 服务发现 | promtail → loki | 报错文本、异常起点 |

分开的理由：`up` 的语义在四种采集面上完全不同。混在一起会出现"CPU 正常但端口 502"这类故障被漏判，也会让 `up==0` 重复触发多个告警（一次故障开三张单，账算不清）。

## 4. 关键修正（踩过的坑，全部实测）

1. **同一主机被 static 与 file_sd 抓两遍** → 删掉 static 主机任务，主机目标只由台账渲染；
2. **云 exporter 只监听 127.0.0.1** → 不开放公网，改 SSH 隧道（systemd `cloud-tunnel`）；
3. **服务端口不发布到宿主机** → 同网络按容器 DNS 抓，资产里用 `metrics_target` 覆盖；
4. **redis 无 /metrics** → `port=0`，不生成目标；
5. **Alertmanager token 不放 query string** → Bearer；
6. **网络设备混进 hosts.json** → `kind` 字段分流，`host_targets()` 直接跳过 `kind=network`；
7. **per-device SNMP 模块名写死** → 目标带 `snmp_module` 标签，Prometheus 用 `__param_module` 下发；
8. **绑定挂载的单文件改了不生效** → `prometheus.yml` 是 bind mount 文件，`sed`/覆盖写会换 inode，容器仍读旧内容；改文件后必须 `docker compose up -d --force-recreate prometheus`（**坑：`/-/reload` 也救不回来**）；
9. **`up==0` 重复开案** → `InstanceDown` 限定 `job=~"assets-hosts|assets-services|demo-unreachable"`，snmp/探测各有专用规则；`demo-unreachable` 再由策略层 `autodiagnose_skip_services` 跳过自动开案，避免常驻演示靶子持续烧预算；
10. **ICMP 需要 raw socket** → blackbox 只加 `cap_add: NET_RAW`，不给 `privileged`；
11. **模拟设备要能制造"接口 down"** → 容器内 `ip link add wan0 type dummy`（宿主 `modprobe dummy`），`ifOperStatus` 才会真的变 2，而不是伪造指标。

## 5. 故障注入（实测）

| 场景 | 注入方式 | 期望告警 | 实测结果 |
|---|---|---|---|
| 接口 down | `docker exec net-snmpd ip link set wan0 down` | InterfaceDown(warning) | 70s 后 pending→firing，`ifOperStatus{ifDescr="wan0"}=2`，已送达 Alertmanager |
| 设备不可达 | `docker stop net-snmpd` | SnmpTargetDown + ProbeFailed(critical) | 见 `evidence/gate1/` 实测记录 |
| 服务端口不通 | `docker stop ms-orders` | ProbeFailed + InstanceDown | W7 用例集已覆盖 |

恢复方式与注入对称：`ip link set wan0 up` / `docker start net-snmpd`，告警自动 resolved（`send_resolved: true`）。

## 6. Loki 与 Grafana

- **promtail 用 docker_sd**（挂 `docker.sock`）而不是静态日志路径：容器重建后 container id 变化，静态路径会漏抓；
- 只保留 `ms-*`、`net-snmpd`、`lab-*` 等关键容器，避免 exporter 心跳日志灌满；
- 标签：`container` / `service`（= compose service，对应 `service_id`）/ `stream`，与资产台账口径一致；
- 保留 7 天（`retention_period: 168h`），单机 filesystem + TSDB；
- Grafana 预置两个仪表板（`deploy/lab/grafana/provisioning/dashboards/`）：
  - **AIOps · 资产总览**：采集 up/total、探测成功数、SNMP 可达、CPU/内存曲线、探测耗时、Loki 错误日志；
  - **AIOps · 网络设备与探测**：接口状态表、SNMP 成功率、入向流量、错包速率、TCP 探测、交换机日志。

## 7. 尚未做（已知边界）

- 真实网络设备（物理交换机）未接；模拟设备的 MIB 只覆盖 IF-MIB，不含厂商私有 MIB；
- SNMPv3（authPriv）未配，当前是 v2c 只读 community（lab 内网可接受，生产必须 v3）；
- 日志未做脱敏与采样，`query_logs` 只按字符上限截断；
- 多副本 Loki / 对象存储未做（单机场景不需要）。
