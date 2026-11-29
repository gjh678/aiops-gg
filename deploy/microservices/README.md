# 轻量微服务基准（6 服务）

给开发机 / 小内存环境用的**真实购物闭环 + 故障演练拓扑**，不是完整 Sock Shop。
完整 Sock Shop 参考编排在 `deploy/archive/docker-compose.full.yml`，建议 4C/8G。

## 拓扑

```text
ms-loadgen
   ├── 浏览 / 加购 / 结算（真实购物流量）
   └── 低频 GET /work（保留旧回归）

ms-frontend:8081
   ├── GET /shop                 店面 UI
   ├── /api/products  ──────────▶ ms-catalogue:8083 ──▶ /data/catalogue.db
   ├── /api/cart      ──────────▶ ms-carts:8082 ──────▶ ms-redis:6379
   ├── /api/orders    ──────────▶ ms-orders:8084 ─────▶ /data/orders.db
   │                                   ├── 读购物车（ms-carts）
   │                                   └── 校验/扣库存（ms-catalogue）
   └── GET /work（保留旧链路递归检查）

ms-orders:8084
   └── GET /shop/probe           业务探针：加购→结算→支付→清理
```

| 服务 | 端口 | 依赖 | 作用 |
|---|---:|---|---|
| `ms-frontend` | 8081 | carts, catalogue, orders | 店面 UI + API 代理 |
| `ms-carts` | 8082 | catalogue, redis | 购物车（Redis，访客 session） |
| `ms-catalogue` | 8083 | redis | 商品 / 价格 / 库存（SQLite） |
| `ms-orders` | 8084 | carts, catalogue, redis | 结算 / 订单 / 模拟支付 |
| `ms-redis` | 6379 | — | 购物车与 session |
| `ms-loadgen` | — | frontend, orders | 真实购物流量 + 低频 /work |

**6 个容器不变**，支付在 `ms-orders` 进程内模拟，不新增 `ms-payment`。

## 启动

```bash
cd deploy/microservices
docker compose up -d
curl http://127.0.0.1:8081/work          # 旧回归入口
curl http://127.0.0.1:8081/api/products  # 商品列表
open http://127.0.0.1:8081/shop          # 店面 UI
curl http://127.0.0.1:8084/shop/probe    # 业务探针
```

端口只绑定 `127.0.0.1`，不直接对公网暴露。

## 数据卷

| 卷 | 挂载点 | 内容 |
|---|---|---|
| `shop-catalogue` | `ms-catalogue:/data` | `catalogue.db`（商品、库存） |
| `shop-orders` | `ms-orders:/data` | `orders.db`（订单、支付状态） |

备份 / 重置：

```bash
docker run --rm -v microservices_shop-orders:/data -v "$PWD":/backup alpine \
  tar czf /backup/orders.tgz -C /data .
curl "http://127.0.0.1:8084/admin/shop-reset?confirm=1"   # 清空订单
curl "http://127.0.0.1:8083/admin/shop-reset?confirm=1"   # 重置商品与库存
```

## API

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/products` | 商品列表（不含探针商品） |
| GET | `/api/products/{sku}` | 商品详情 |
| GET | `/api/cart` | 当前访客购物车 |
| POST | `/api/cart/items` | 加购 `{sku, quantity}` |
| PATCH | `/api/cart/items/{sku}` | 改数量 `{quantity}` |
| DELETE | `/api/cart/items/{sku}` | 删除一项 |
| DELETE | `/api/cart` | 清空 |
| POST | `/api/orders/draft` | 创建待支付订单（扣库存，支持 `Idempotency-Key`） |
| POST | `/api/orders/{id}/pay` | 付款页确认支付 `{method: balance/card/cod}` |
| POST | `/api/orders/{id}/cancel` | 取消待支付订单并回滚库存 |
| GET | `/api/orders` | 我的订单（当前访客，含付款记录） |
| GET | `/api/orders/{order_id}` | 订单详情（仅当前访客可见） |
| POST | `/api/orders` | 一键下单+支付（兼容探针 / loadgen） |
| GET | `/shop/probe` | 业务探针（GET，`Cache-Control: no-store`） |

购物车 key 为 `cart:{shop_sid}`，TTL 7 天；访客 cookie 首次访问自动下发。

## 页面

| 位置 | 内容 |
|---|---|
| `/shop` | 商品列表、商品详情、购物车 |
| 购物车「去结算」 | 付款页：订单摘要、支付方式（余额/银行卡/货到付款）、确认支付 |
| 支付后 | 结果页：成功/失败、订单号、金额、订单状态、支付状态 |
| 顶部「我的订单」 | 当前访客的订单列表，展开可看商品快照与每笔付款记录 |

付款记录存在 `orders.db` 的 `payments` 表：一笔订单可以有成功、超时、拒绝等多次尝试；
支付失败会立即回滚库存，取消待支付订单同样回滚。全程不接真实支付。

## 业务探针

`ops/probes/business.json` 的 `OrderBusinessDown` 指向：

```text
http://127.0.0.1:8084/shop/probe
```

探针用专用访客和 `PROBE-001` 走真实「加购 → 结算 → 支付」，订单标记
`is_probe=true`，采样后删单并回滚库存；响应：

```json
{"service":"ms-orders","status":"ok","payment_status":"paid",
 "order_id":"ORD-...","order_status":"paid"}
```

HTTP 200 但 `status=degraded` 仍判失败，由 `app/business_probe.py` 做确定性断言。

## 应用层故障

全部保持容器 Up，故障开关只存在**进程内存**，`docker restart` 即清除。

```bash
# 支付超时（ms-orders）
curl "http://127.0.0.1:8084/admin/shop-fault?mode=payment_timeout&on=1"
# 支付拒绝（ms-orders）
curl "http://127.0.0.1:8084/admin/shop-fault?mode=payment_declined&on=1"
# 下单接口 500（ms-orders）
curl "http://127.0.0.1:8084/admin/shop-fault?mode=order_500&on=1"
# 库存冲突（ms-orders）
curl "http://127.0.0.1:8084/admin/shop-fault?mode=stock_conflict&on=1"
# 购物车延迟 2s（ms-carts）
curl "http://127.0.0.1:8082/admin/shop-fault?mode=carts_latency&on=1"
# 清除
curl "http://127.0.0.1:8084/admin/shop-fault?mode=&on=0"
```

错误文案是真实业务错误（如「支付处理超时，订单未生效」），不出现
`injected failure`。旧的 `/admin/fail`、`/admin/latency` 仍保留给 `/work` 回归。

## 告警规则

`deploy/monitoring/rules.yml` 的 `microservice` 组包含：

- `MicroserviceDown`：`up{job="microservices"} == 0`
- `MicroserviceHighErrorRate`：5xx 比例 > 5%
- `MicroserviceHighLatency`：平均耗时 > 1s
- `MicroserviceDependencyDown`：依赖健康检查失败

## 资源

每个 Python 服务 `mem_limit: 64m`，redis `32m`，loadgen `32m`；
整组常驻约 100MB，适合 2C/2G 开发机。完整 Sock Shop 请换 4C/8G。
