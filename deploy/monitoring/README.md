# 监控栈配置（Prometheus + Alertmanager + Grafana + node-exporter）

这份目录是 **2026-11-04 服务器实际运行的监控配置**，从 `/root/monitoring` 回收入库，
避免「阈值只改在服务器、重装即丢失」。

## 组件与端口

| 组件 | 镜像 | 监听 |
|---|---|---|
| Prometheus | `prom/prometheus:v2.53.0` | `127.0.0.1:9090` |
| Alertmanager | `prom/alertmanager:v0.27.0` | `127.0.0.1:9093` |
| Grafana | `grafana/grafana:11.1.0` | `127.0.0.1:3000` |
| node-exporter | `prom/node-exporter:v1.8.2` | `127.0.0.1:9100` |

所有端口只绑定 `127.0.0.1`，不直接对公网暴露。

## 文件说明

```text
prometheus.yml          抓取配置（含演示目标 demo-unreachable / slow-probe）
rules.yml               告警规则（主机资源 10 条 critical + 12 条 warning）
docker-compose.yml      监控栈编排
alertmanager.yml.tmpl   Alertmanager 模板，Token 用占位符
install.sh              渲染真实配置并启动
```

## 部署

```bash
cd deploy/monitoring
AIOPS_ACCESS_TOKEN='<平台 ACCESS_TOKEN>' ./install.sh
```

`install.sh` 会把 `alertmanager.yml.tmpl` 渲染成 `alertmanager.yml`（权限 600），
后者已加入 `.gitignore`，不会把 Token 提交到仓库。

## 告警接入链路

```text
node-exporter → Prometheus(rules.yml) → Alertmanager → 平台
                                      POST /api/alerts/webhook?token=***
```

Alertmanager 的 webhook 不支持自定义请求头，所以平台同时接受 `?token=` 查询参数。
平台侧落盘位置：`ops/alerts/alerts.jsonl`。

## 演练专用目标

`prometheus.yml` 里有两个非生产目标，用于验证告警链路：

- `demo-unreachable:9999`：停掉容器会触发 `InstanceDown`，恢复后 `up=1`；
- `slow-probe:18080`：宿主机上的慢响应探针，用于触发 `ScrapeTargetSlow`。

另有 `microservices` job，抓取 `deploy/microservices/` 里的 4 个 Python 服务：

```text
ms-frontend:8081 / ms-carts:8082 / ms-catalogue:8083 / ms-orders:8084
```

对应 `rules.yml` 的 `microservice` 组包含 `MicroserviceDown`、
`MicroserviceHighErrorRate`、`MicroserviceHighLatency`、`MicroserviceDependencyDown`。

正式环境可以删除这些演练目标，或把它们挪到单独的 `prometheus-drill.yml`。
