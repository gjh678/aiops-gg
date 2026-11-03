# deploy · 本地可复现实验环境（VM Docker）

## 结论

已选定方案 1：**本地 Docker 化**。运行环境为 Ubuntu 24.04 VM（4C/7.7G/196G），
Docker 29.6 + Compose v5.1。VM IP：`192.168.1.4`（桥接，宿主机可直接访问）。

## 架构

```text
Windows 宿主机（仓库源码，Codex 工作区）
    └── scp/git 同步 → Ubuntu VM
          └── docker compose
               ├── Sock Shop 13 个微服务（被观测系统）
               ├── Prometheus + cAdvisor + node-exporter（指标）
               ├── Grafana（可视化）
               ├── Alertmanager（告警）
               └── [logs profile] Loki + Promtail（日志）
```

## 文件

| 文件 | 作用 |
|---|---|
| `docker-compose.yml` | 业务 + 观测全栈编排 |
| `prometheus/prometheus.yml` | 抓取目标配置 |
| `prometheus/alerts.yml` | SLO/容器存活告警规则 |
| `alertmanager/alertmanager.yml` | 告警路由（落盘） |
| `grafana/provisioning/` | 数据源自动配置 |
| `loki/`、`promtail/` | 日志链路（`--profile logs` 启用） |
| `chaos/chaos.sh` | 故障注入脚本（人工在 VM 内执行） |

## 使用

```bash
# 在 VM 上
docker compose up -d              # 核心栈
docker compose --profile logs up -d   # 加日志栈

# 访问（宿主机浏览器）
http://192.168.1.4:8080    # Sock Shop 前端
http://192.168.1.4:3000    # Grafana（admin / aiops）
http://192.168.1.4:9090    # Prometheus
http://192.168.1.4:9093    # Alertmanager
```

## 故障注入（人工执行）

```bash
bash chaos/chaos.sh carts-stop      # 模拟 carts 服务故障
bash chaos/chaos.sh carts-db-stop   # 模拟数据库故障（对应毕设 carts-db-500 案例）
bash chaos/chaos.sh status
```

## 边界

- 这是**本地容器化实验环境**，不是生产环境；
- cAdvisor/node-exporter 观测的是 VM，不代表真实服务器容量；
- 故障注入命令一律人工执行，AIOps 内核只读不写。
