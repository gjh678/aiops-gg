# 赛前演示 Runbook（2026-11-30 定稿）

> 比赛版本口径：**基于 r8**（tag `pre-competition-20261129-r8` → `b1e2f16`）。
> 平台实际运行在 `r9` release（= r8 基线 + 采集目标 UI + 运行开关底栏 UI 调整），答辩按"基于 r8"表述。
> 商城侧代码在 `main`（含支付失败 504 诊断修复、购物闭环、付款页）。

## 一、当前环境

| 项 | 值 |
|---|---|
| 平台进程 | systemd `aiops-platform.service`，`/root/releases/aiops-precomp-20261130-r9`，端口 8000 |
| 平台回滚 | r8 release 保留（`/root/releases/aiops-precomp-20261129-r8`），drop-in 备份 `90-stage1-release.conf.bak-20261130` |
| 商城入口 | `http://47.99.2.222/shop`，Nginx Basic Auth（账号 root） |
| 工作台入口 | `http://47.99.2.222:8000/workbench`（页面公开，数据接口需 `X-Access-Token`） |
| 商城容器 | ms-redis / ms-catalogue / ms-carts / ms-orders / ms-frontend / ms-loadgen，共 6 个 |
| 数据卷 | `microservices_shop-catalogue`、`microservices_shop-orders` |
| 业务探针 | `OrderBusinessDown` → `http://127.0.0.1:8084/shop/probe` |
| 前端静态版本 | `wb-theme.css?v=66`、`mobile.css?v=13`（改样式必须同步提升版本号，否则浏览器用缓存） |

## 二、演示前 10 分钟检查

```bash
# 1. 6 个容器全部 Up
docker ps --format '{{.Names}} {{.Status}}' | grep '^ms-'

# 2. 业务探针健康（应返回 ok / paid）
curl -s http://127.0.0.1:8084/shop/probe

# 3. 开关状态：自动诊断开、审批后执行开、免审批修复关
cat /root/aiops/ops/state/switches.json

# 4. 工单列表（只应有旧好样本，或空）
TOKEN=$(grep '^ACCESS_TOKEN=' /root/releases/aiops-precomp-20261130-r9/.env | cut -d= -f2-)
curl -s -H "X-Access-Token: $TOKEN" 'http://127.0.0.1:8000/api/team/cases?limit=10'

# 5. 库存重置到种子值 24 / 16 / 40 / 12
curl -s 'http://127.0.0.1:8083/admin/shop-reset?confirm=1'
```

**不要停 ms-loadgen。** 停它会让 Agent 把根因判成 loadgen，而不是 ms-orders。

## 三、主演示脚本

1. 打开 `http://47.99.2.222/shop`，浏览商品 → 加购 → 去结算 → 付款页 → 确认支付，展示订单与付款记录。
2. 注入应用层故障：

```bash
curl -s 'http://127.0.0.1:8084/admin/shop-fault?mode=payment_timeout&on=1'
```

3. 等 15–20 秒，`/shop/probe` 连续失败 3 次，平台自动生成 `OrderBusinessDown` 工单。
4. 打开新工单，展示：
   - 根因：`ms-orders`
   - 证据：容器日志 `shop payment failed order=... reason=timeout`
   - 指标：`ms_requests_total{path="/api/orders/:id/pay",code="504"}`
   - 处置：`docker restart ms-orders`（待审批）
5. 手机审批执行。
6. 平台重启 `ms-orders` → 内存故障清空 → `/shop/probe` 连续 3 次通过 → 自动关单。
7. 回商城再下一单，确认恢复。

## 四、判定标准

| 环节 | 通过标准 |
|---|---|
| 告警 | `OrderBusinessDown`，实例 `ms-orders:8084` |
| 根因 | **ms-orders**；不能是 ms-loadgen，不能是"容器停止" |
| 证据 | 至少含 `shop payment failed` 日志或 pay 接口 504 |
| 审批 | `awaiting_approval` → `approved` → `executing` → `verifying` → `closed` |
| 恢复 | 探针连续 3 次 `ok / paid`，库存无异常 |
| 关单 | 有平台真实执行记录（非 dry_run），不是 external_manual |

## 五、故障模式

| 模式 | 注入位置 | 现象 | 修复 |
|---|---|---|---|
| `payment_timeout` | ms-orders | 探针 degraded / timeout，pay 接口 504 | 重启 ms-orders |
| `payment_declined` | ms-orders | 探针 degraded / declined，pay 接口 504 | 重启 ms-orders |
| `order_500` | ms-orders | 下单 500，文案"订单服务暂时不可用" | 重启 ms-orders |
| `stock_conflict` | ms-orders | 下单 409，库存不足 | 重启 ms-orders |
| `carts_latency` | ms-carts | 购物车响应慢约 2s，探针可能超时 | 重启 ms-carts |

清除故障：

```bash
curl -s 'http://127.0.0.1:8084/admin/shop-fault?mode=&on=0'
# 延迟在 ms-carts：
curl -s 'http://127.0.0.1:8082/admin/shop-fault?mode=&on=0'
```

## 六、库存 / 订单对账

```text
重置时库存 = 当前库存 + 已支付订单数量 + 未取消的待支付占用
```

只统计**最近一次库存重置之后**的订单；历史订单跨多次重置，不能直接套公式。
探针订单 `is_probe=true`，采样后自动删单并回滚库存，不参与对账。

## 七、换电脑演示

所有系统都跑在服务器 `47.99.2.222` 上，本地电脑只是浏览器 + SSH 客户端，换电脑可行。需要带：

1. **商城账号密码**（Nginx Basic Auth，账号 root）。
2. **平台访问令牌**（`ACCESS_TOKEN`，浏览器打开 `/workbench` 后在设置里填，或接口用 `X-Access-Token` 头）。
3. **SSH 私钥**（`~/.ssh/aiops_ops`）——故障注入、库存重置、探针检查都是服务器本机 `127.0.0.1` 命令，公网未暴露 admin 接口，必须 SSH 到服务器执行。
4. **手机**——审批执行只能在手机端点。

不用带的：Docker、Redis、任何本地服务（本机 `scripts/shop_local.py` 只是离线演示，与比赛无关）。

## 八、回滚与应急

| 场景 | 动作 |
|---|---|
| 商城代码异常 | 用 `/root/releases/backups/microservices-before-pay-*.tar.gz` 恢复，`docker compose up -d` |
| 前端样式改坏 | 用 `app/static/*.bak-ctlbar-20261130` 还原，并同步改回 `?v=` 版本号 |
| 平台异常 | drop-in 切回 r8 release，`systemctl restart aiops-platform` |
| 故障没清 | `docker restart ms-orders`（内存态必清） |
| 工单根因不对 | **不要审批**，清故障、归档工单，修证据后重跑 |
| 库存耗尽 | `curl 'http://127.0.0.1:8083/admin/shop-reset?confirm=1'` |

## 九、答辩口径

- 支付是**模拟支付**：成功 / 超时 / 拒绝三态，不接真实支付网关。
- 故障是**应用层故障**，容器全程 Up；主演示不靠停容器。
- `ms-loadgen` 是流量源，不是故障源，不要为保库存停它。
- 平台执行的是真实 `docker restart ms-orders`，审批记录可在工单时间线里查。
- 版本口径：**基于 r8**；平台运行在 r9 release（r8 + UI 调整），商城代码在 main。
