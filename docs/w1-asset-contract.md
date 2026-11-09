# W1 · 多资产契约

- 日期：2026-11-09
- 对应方案：W1「多资产契约」；验收门 G1「资产与采集」
- 代码：`app/assets.py`、`app/api/asset_routes.py`、`scripts/gen_file_sd.py`、`app/static/assets.html`
- 目标发现：Prometheus `file_sd_configs`（`assets-hosts` / `assets-services` 两个 job）

## 1. 契约

### 1.1 主机（asset）

| 字段 | 必填 | 约束 |
|---|---|---|
| `asset_id` | ✅ | 小写字母/数字/连字符，3–64 位，**不可变**；改名不改 ID |
| `hostname` | ✅ | 展示名，可改 |
| `mgmt_ip` | ✅ | 合法 IPv4/IPv6 |
| `env` | ✅ | `prod` / `staging` / `lab` |
| `site` | ✅ | 站点/网段标识，用于安全域与责任划分 |
| `exporter_port` | | 默认 9100 |
| `labels` | | 附加标签；**禁止覆盖** `asset_id/env/site/service/job/instance/hostname` |
| `owner` / `platform` / `maintenance_window` | | 责任人、平台类型、维护窗口 |

### 1.2 服务（service）

| 字段 | 必填 | 约束 |
|---|---|---|
| `service_id` | ✅ | 同上；工单与证据引用它 |
| `name` | ✅ | 展示名 |
| `asset_id` | ✅ | 必须指向已存在的 asset |
| `port` | | 0 表示不直接抓取（如内部依赖） |
| `depends_on` | | `service_id` 数组；必须存在、不能自依赖、**不能成环** |
| `metrics_path` | | 默认 `/metrics` |

### 1.3 标签契约（file_sd 输出）

主机目标：`asset_id`、`hostname`、`env`、`site`（+ 自定义 labels）
服务目标：`asset_id`、`service`、`env`、`site`

> 一条告警的 `labels.asset_id` 是跨主机定位的唯一依据；`instance` 只是抓取地址，不能当资产身份。

## 2. 使用方式

### 2.1 改资产

```bash
vim ops/assets/assets.json          # 唯一事实源
python scripts/gen_file_sd.py       # 生成 ops/assets/targets/{hosts,services}.json
curl -X POST http://127.0.0.1:9090/-/reload   # Prometheus 热加载（compose 已开 lifecycle）
curl -X POST http://127.0.0.1:8000/api/assets/reload \
  -H "X-Access-Token: $ACCESS_TOKEN"           # 平台热加载
```

### 2.2 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/assets` | 资产 + 服务 + 摘要 |
| GET | `/api/assets/{asset_id}` | 单资产及其服务 |
| GET | `/api/assets/services/{service_id}` | 单服务 |
| GET | `/api/assets/file-sd` | 渲染结果（调试） |
| POST | `/api/assets/reload` | 热加载 |

页面：`/assets?token=<ACCESS_TOKEN>`（最小台账：主机、服务、依赖、环境分布）。

## 3. 校验规则（不合法直接拒绝加载）

1. `asset_id` / `service_id` 必须唯一；
2. `env` 必须枚举内；`mgmt_ip` 必须合法；
3. `service.asset_id` 必须存在；
4. `depends_on` 必须存在、不能自依赖、不能成环；
5. `labels` 不能覆盖保留键。

错误一次性全部返回（分号分隔），避免改一个报一个。

## 4. 验收（G1）

| 项 | 通过标准 | 证据 |
|---|---|---|
| 两台主机唯一映射 | `host-cloud-01` / `host-vm-01` 各一条 targets | `GET /api/assets/file-sd` |
| 标签完整 | 每个 target 带 asset_id/env/site | `hosts.json` / `services.json` |
| 缺标签可观测 | 非法 labels 被拒绝并报错 | `tests/test_assets.py::test_reserved_label_rejected` |
| 服务可追溯到主机 | `GET /api/assets/{id}` 返回 services | API 测试 |
| 依赖无环 | 环被拒绝 | `test_dependency_cycle` |

## 5. 已知边界

- 第二台主机（`host-vm-01`）的 node-exporter 在 W4 部署，当前该 target 会 down；
- 云主机 node-exporter 只监听 `127.0.0.1`，W4 需要改为受控监听 + 防火墙白名单，或走 SSH 隧道；
- 资产目录暂用 JSON（不引入 PyYAML），file_sd 原生支持。
