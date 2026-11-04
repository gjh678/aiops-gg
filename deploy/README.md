# deploy · 部署与实验环境

这个目录只放**可复现的部署资产**，不把运行时数据和密钥提交进仓库。

## 两条部署线

| 形态 | 组成 | 建议配置 | 用途 |
|---|---|---|---|
| 平台单机 | 平台 + Prometheus + Alertmanager + Grafana + node-exporter | 2C / 2G 起 | 日常开发、演示、轻量实验 |
| 轻量微服务基准 | 平台 + 6 个 Python 服务（frontend / carts / catalogue / orders / redis / loadgen） | 2C / 2G 可跑 | 微服务故障演练、日常迭代 |
| 完整 Sock Shop | 平台 + 13 个服务 + MySQL + RabbitMQ | **4C / 8G 起** | 最终论文实验、跨服务根因验证 |

当前开发机（47.99.2.222，2C/1.7G）只跑前两种。完整 Sock Shop 不要和平台抢内存，
建议放在独立的 4C/8G 实验机；仓库里保留了参考编排，但旧镜像需要先验证。

## 目录

| 路径 | 用途 |
|---|---|
| `monitoring/` | **当前监控栈**：Prometheus / Alertmanager / Grafana / node-exporter；Token 用模板渲染 |
| `microservices/` | **当前轻量微服务基准**：6 个容器 + Prometheus 抓取 + 4 条微服务告警规则 |
| `recovery_patch/` | 症状探针补丁与验证脚本（历史补丁，当前代码已内置） |
| `archive/` | 旧版独立 Prometheus / Alertmanager / Loki / Promtail / chaos 配置，仅历史参考 |
| `archive/docker-compose.full.yml` | 完整 Sock Shop 13 服务参考编排（旧镜像，上生产前需复核） |

## 快速开始

### 1. 监控栈

```bash
cd deploy/monitoring
AIOPS_ACCESS_TOKEN='<平台 ACCESS_TOKEN>' ./install.sh
```

`install.sh` 会把 `alertmanager.yml.tmpl` 渲染成真实配置（权限 600），
真实 `alertmanager.yml` 已加入 `.gitignore`。

### 2. 轻量微服务基准

```bash
cd deploy/microservices
docker compose up -d
curl http://127.0.0.1:8081/work
```

服务加入 `monitoring_default` 网络，Prometheus 通过 `ms-frontend:8081` 等
服务名抓取 `/metrics`。端口只绑定 `127.0.0.1`，不直接对公网暴露。

### 3. 完整 Sock Shop（4C/8G 实验机）

```bash
cd deploy/archive
docker compose -f docker-compose.full.yml up -d
```

这是从早期 VM 环境回收的参考编排，镜像较旧；正式实验前先核对镜像、
端口和资源限制，不建议直接在生产服务器上 `up`。

## 资源边界

- 平台自身（含监控）常驻约 300–400MB；
- 轻量 6 服务基准约 100MB；
- 完整 Sock Shop 的 Java 服务 + MySQL + RabbitMQ 保守估计 1.5–2.5GB；
- 在 2C/1.7G 机器上硬跑完整栈会触发 swap/OOM，实验数据不可信。

## 安全约定

- 监控与微服务端口默认只绑 `127.0.0.1`；
- 真实 Token、密码、SSH 配置不进仓库；
- 执行层必须显式配置 `AIOPS_SSH_HOST`，没有默认主机；
- 故障注入脚本只允许在实验环境执行。
