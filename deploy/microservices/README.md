# 轻量微服务基准（6 服务）

这是给开发机 / 小内存环境用的**微服务故障演练拓扑**，不是完整 Sock Shop。
完整 Sock Shop 参考编排在 `deploy/archive/docker-compose.full.yml`，建议 4C/8G。

## 拓扑

```text
ms-loadgen
   ├── GET ms-frontend:8081/work
   │        ├── ms-carts:8082/work
   │        │      ├── ms-catalogue:8083/work
   │        │      │      └── ms-redis:6379
   │        │      └── ms-redis:6379
   │        └── ms-catalogue:8083/work
   └── GET ms-orders:8084/work
            └── ms-carts:8082/work
```

| 服务 | 端口 | 依赖 | 作用 |
|---|---:|---|---|
| `ms-frontend` | 8081 | carts, catalogue | 入口服务 |
| `ms-carts` | 8082 | catalogue, redis | 购物车 |
| `ms-catalogue` | 8083 | redis | 商品目录 |
| `ms-orders` | 8084 | carts | 订单 |
| `ms-redis` | 6379 | — | 缓存 |
| `ms-loadgen` | — | frontend, orders | 每 2 秒产生流量 |

## 启动

```bash
cd deploy/microservices
docker compose up -d
curl http://127.0.0.1:8081/work
curl http://127.0.0.1:8081/metrics
```

服务加入 `monitoring_default` 网络，Prometheus 通过服务名抓取 `/metrics`。
端口只绑定 `127.0.0.1`，不直接对公网暴露。

## 故障注入

```bash
# 服务宕机
docker stop ms-carts

# 缓存宕机
docker stop ms-redis

# 注入延迟（毫秒，0 表示恢复）
curl "http://127.0.0.1:8082/admin/latency?ms=2000"
curl "http://127.0.0.1:8082/admin/latency?ms=0"

# 注入 500
curl "http://127.0.0.1:8082/admin/fail?on=1"
curl "http://127.0.0.1:8082/admin/fail?on=0"
```

## 告警规则

`deploy/monitoring/rules.yml` 的 `microservice` 组包含：

- `MicroserviceDown`：`up{job="microservices"} == 0`
- `MicroserviceHighErrorRate`：5xx 比例 > 5%
- `MicroserviceHighLatency`：平均耗时 > 1s
- `MicroserviceDependencyDown`：依赖健康检查失败

## 资源

每个 Python 服务 `mem_limit: 64m`，redis `32m`，loadgen `32m`；
整组常驻约 100MB，适合 2C/2G 开发机。完整 Sock Shop 请换 4C/8G。
