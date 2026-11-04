# deploy/archive · 历史部署配置

这里的文件来自 2026-10 早期 VM 实验环境（Ubuntu 24.04，4C/7.7G，192.168.1.4），
**不属于当前 47.99.2.222 开发机的运行配置**，仅作历史参考。

| 路径 | 内容 | 当前替代 |
|---|---|---|
| `prometheus/` | 旧版 Prometheus 抓取与告警规则 | `deploy/monitoring/prometheus.yml`、`rules.yml` |
| `alertmanager/` | 旧版告警路由 | `deploy/monitoring/alertmanager.yml.tmpl` |
| `loki/`、`promtail/` | 日志链路配置（未启用） | 暂无，日志采集为计划项 |
| `chaos/` | 旧版人工故障注入脚本 | `eval/drill/` 真实演练脚本 |
| `docker-compose.full.yml` | 完整 Sock Shop 13 服务参考编排 | `deploy/microservices/docker-compose.yml`（轻量基准） |

## 使用边界

- 旧配置里的主机 IP、镜像 tag、挂载路径都可能已失效；
- `docker-compose.full.yml` 的 Java/MySQL 服务对内存要求较高，建议 4C/8G 起；
- 不要在当前 2C/1.7G 开发机上直接 `up` 完整栈；
- 这些文件保留是为了说明"早期环境怎么搭的"，不是当前部署入口。
