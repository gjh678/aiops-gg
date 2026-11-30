# AIOps Agent Platform

> 一个接在现有监控之上的**值班助手 + 工单系统**：诊断要带证据，处置要过审批，恢复要用业务请求证明。

**当前应用版本：v0.3.11**（tag `v0.3.11` → `7a20cab`，2026-11-27）

**赛前冻结基线：`pre-competition-20261129-r8`**（2026-11-29，提交 `b1e2f16`）。

r8 在 v0.3.11 之后，包含真实购物闭环、付款页、购买记录与业务探针；主分支此后还包含工作台采集目标明细等更新。

自研 ReAct 内核 + 三岗协同状态机 + 症状/业务探针 + 可插拔工具层，持续回答四个问题：

**它怎么想的？结论对不对？修复动作打的是哪个目标？故障真的恢复了吗？**

---

## 这是什么

一个面向微服务故障的 **AIOps 受控诊断与恢复原型**。

它不采集监控数据，而是接在 Prometheus / Alertmanager / 现有告警之上，完成：

```text
告警或业务探针失败
  → 三岗协同（调度 / 诊断 / 处置）
  → 证据链
  → 动作候选与执行前预检
  → 人工审批
  → 平台执行或人工修复
  → 独立业务探针验证
  → 按实际处置来源关单与复盘
```

它解决的不是“监控有没有数据”，而是：

- 根因是什么，证据够不够，证据是否指向当前目标；
- 处置动作是否安全、目标是否正确、能否审计；
- 命令成功后，业务是否真的恢复；
- 如果由人工修复，审计记录会不会被误写成平台自动执行。

### 三条不能混用的判断

```text
诊断正确 ≠ 修复正确
命令成功 ≠ 业务恢复
业务恢复 ≠ 平台修好的
```

### 它不是什么

- 不是通用聊天机器人；
- 不是 APM / 指标采集 / 日志平台；
- 不是无人值守的自动修复平台；
- 当前是单机可运行原型，不是开箱即用的企业高可用产品。

### 适合谁

- 想把 LLM 接入运维流程，但不愿让模型直接执行任意命令的团队；
- 需要可追溯诊断证据、审批、工单和恢复验收的值班场景；
- 学习 ReAct、多角色编排、MCP、RAG 和 AI 应用工程化的开发者。

---

## 可验证的受控恢复（RECOVER）

比赛和演示聚焦一个真实困境：**所有容器都在运行，用户却无法完成付款。**

平台需要自己定位故障目标，经受控动作修复，再用独立业务请求证明恢复。

### 演示环境

团队自行实现的轻量 `ms-*` 购物系统，不是 Sock Shop：

```text
ms-loadgen
   ├─ 浏览 / 加购 / 结算（真实购物流量）
   └─ 低频 GET /work（保留旧回归）

ms-frontend:8081
   ├─ GET /shop                 店面 UI
   ├─ /api/products  ──▶ ms-catalogue:8083 ──▶ catalogue.db
   ├─ /api/cart      ──▶ ms-carts:8082     ──▶ ms-redis:6379
   ├─ /api/orders    ──▶ ms-orders:8084    ──▶ orders.db
   └─ GET /work（旧链路递归检查）

ms-orders:8084
   └─ GET /shop/probe           业务探针：加购→结算→支付→清理
```

购物闭环包含商品、购物车、结算、付款页、订单查询和付款记录。支付在 `ms-orders`
进程内模拟，不接真实支付。

### 业务探针，而不是容器状态

业务探针配置在 `ops/probes/business.json`（`OrderBusinessDown`），指向：

```text
http://127.0.0.1:8084/shop/probe
```

探针使用专用访客走真实「加购 → 结算 → 支付」，下单后清理并回滚库存。判定条件：

```text
status=ok / payment_status=paid / order_id 非空
连续 3 次通过（interval 5s，max_wait 60s）
HTTP 200 但 status=degraded 仍判失败
```

因此“容器 running”“命令返回 0”“Prometheus up”都不能替代业务恢复结论。

### 应用层故障，容器全部在线

用于验证“进程正常但业务失败”的场景：

```bash
# 支付超时（ms-orders）
curl "http://127.0.0.1:8084/admin/shop-fault?mode=payment_timeout&on=1"
# 支付拒绝 / 下单 500 / 库存冲突（ms-orders）
curl "http://127.0.0.1:8084/admin/shop-fault?mode=order_500&on=1"
# 购物车延迟（ms-carts）
curl "http://127.0.0.1:8082/admin/shop-fault?mode=carts_latency&on=1"
# 清除
curl "http://127.0.0.1:8084/admin/shop-fault?mode=&on=0"
```

故障开关只存在进程内存，`docker restart` 即清除。容器停止类场景仅用于盲测与录屏。

### 处置与证据边界

| 环节 | 当前做法 |
|---|---|
| 目标校验 | 资产台账是目标身份的唯一来源；动作目标必须与审批、预检绑定的目标一致 |
| 执行 | 只允许 `docker restart/start/stop` 白名单动作；必须显式配置 `AIOPS_SSH_HOST` |
| 审批 | 写操作默认需要人工审批；审批人与执行绑定 |
| 关单 | 必须有与工单告警、目标、本次处置对应且新鲜的恢复证据 |
| 来源 | 平台执行与人工修复分别留痕，不把人工恢复写成自动执行 |
| 失败 | 动作成功但业务未恢复时保持工单打开，不自动重复执行 |

关于真实执行：平台具备白名单执行与审批链路，线上曾验证过 `docker restart` 类动作。
是否真正落盘执行由部署开关决定；演示与回归中的演练记录不能被表述为“平台已修复”。

---

## 快速开始

```bash
# 1. 从冻结基线检出（不要复制含 .env、运行数据的本地目录）
git clone https://github.com/gjh678/aiops-gg.git aiops
cd aiops
git switch -c competition-r8 pre-competition-20261129-r8

# 2. 建环境
python -m venv .venv
source .venv/bin/activate          # Windows: .venv/Scripts/activate
pip install -r requirements.txt

# 3. 配置（.env 不入库）
cp .env.example .env
# 填入 LLM_API_KEY；生成 ACCESS_TOKEN

# 4. 起服务
uvicorn app.main:app --host 127.0.0.1 --port 8000

# 5. 验证
curl http://127.0.0.1:8000/health
```

长期运行使用 systemd：

```bash
sudo env RUN_USER=root PORT=8000 bash scripts/install_native_one_click.sh
```

运行测试：

```bash
pytest -q
```

以当前提交的实际测试结果为准，不在文档中固化历史通过数。

### 启动购物演练环境

```bash
cd deploy/microservices
docker compose up -d

curl http://127.0.0.1:8081/api/products  # 商品
open http://127.0.0.1:8081/shop          # 店面
curl http://127.0.0.1:8084/shop/probe    # 业务探针
```

容器端口只绑定 `127.0.0.1`。当前实验环境通过 Nginx + Basic Auth 暴露 `/shop`
用于受控演示，仍是 HTTP；对外使用前必须换成 HTTPS 并改用正式访问控制。

重置演示数据：

```bash
curl "http://127.0.0.1:8084/admin/shop-reset?confirm=1"   # 清空订单
curl "http://127.0.0.1:8083/admin/shop-reset?confirm=1"   # 重置商品与库存
```

详细拓扑、API、数据卷与故障开关见
[`deploy/microservices/README.md`](deploy/microservices/README.md)。

---

## 架构

```text
HTTP 层        app/             FastAPI 路由、鉴权、配置、工作台、业务探针工作器
编排层        team/            三岗状态机、角色提示词、工单持久化、证据审计
内核层        agent/           ReAct 循环、终止判定、上下文策略、轨迹记录
              kernel/aiops/    领域模型、fixture runner、轨迹结构
模型层        llm/             协议抽象、OpenAI 兼容客户端、成本账本
能力层        tools/ rag/       只读工具、知识库检索、MCP 出口
              mcp_servers/
数据层        Prometheus       指标与告警
              ops/alerts/      告警 JSONL
              ops/tickets/     工单 JSON
              ops/probes/      业务探针配置
              ops/audit/       执行审计
```

目录：

```text
app/                   HTTP 层与恢复/业务探针
  api/                 告警、资产、恢复、三岗、巡检接口
  recovery.py          症状探针与规则阈值解析
  business_probe.py    业务探针断言
  business_probe_worker.py  周期采样与告警
  workflow.py          状态机与审计轨迹
team/                  三岗编排、证据审计、角色提示词、工单存储
agent/                 ReAct 内核
kernel/aiops/          领域模型与轨迹
llm/                   模型适配与成本账本
tools/                 只读工具
rag/                   知识库检索与评测
mcp_servers/           MCP 封装
deploy/monitoring/     Prometheus / Alertmanager / Grafana / node-exporter
deploy/microservices/  轻量 6 服务真实购物闭环
deploy/archive/        旧版完整编排，仅历史参考
eval/drill/            故障注入与演练驱动
scripts/               安装、巡检、商城本地启动
tests/                 单元与接口测试
docs/                  设计文档、演练报告、部署手册
```

---

## 核心能力

### 1. 三岗协同 + 显式审批状态机

```text
调度岗（分级/派单） → 诊断岗（取证/定根因） → 处置岗（分级方案）
→ 人工审批 → 执行 → 待验证 → 客观采证 → 关单
```

「命令返回成功」和「故障已恢复」是两个不同的事实。`executing` 只能迁移到
`verifying`；`verifying → closed` 必须携带验证依据，空对象会被拒绝。

### 2. 症状探针与业务探针

- 症状探针直接查“故障是否还在发生”，阈值从告警规则表达式解析，避免硬编码漂移；
- 业务探针直接请求受影响的业务入口，检查响应内容与连续成功次数；
- 两者都不信任“告警已消失”或“容器在运行”。

### 3. 证据五标签与结论引用约束

诊断落盘前统一审计，每条证据补齐：

```text
metric / value / unit / source / at / raw_ref
```

每条 finding 必须引用真实存在的 evidence id；悬空引用会被移入 `unverified`。

### 4. 执行前预检与白名单

- 资产台账登记运行时类型与目标；
- 动作前校验目标存在、运行时匹配、前置换算；
- 模型输出禁止 `||`、`&&`、`|`、`;` 和重定向；
- 执行层必须显式配置主机，没有默认目标。

### 5. ReAct 内核工程化

- 终止条件：结论产出 / 步数上限 / 预算耗尽 / 重复动作；
- 重复动作检测：动作 + 参数指纹；
- 观测压缩：摘要进上下文，原始数据落盘按需回读；
- 可回放 Step：thought / action / 参数 / 观测 / token / 成本。

### 6. 巡检日报与容量预测

- `/inspection`：10 个冻结对象，`healthy / anomaly / missing` 三态，不把无样本当健康；
- `/api/capacity/disks`：基于 node_exporter 6 小时趋势预测 7 天，只读；
- SLO、工单草稿、日志摘要均为只读接口。

### 7. 系统助手、知识库与 MCP

- 系统助手：多会话、文档引用、SSE 流式、告警/工单上下文；
- 多租户知识库：公共 `docs/` 只读 + 租户私有 `kb.db`，检索前按 `tenant_id` 过滤；
- MCP：独立协议入口 `/mcp/`，只读工具，支持资产作用域；
- 成本：调用前预算闸门，按次记账。

### 8. 告警协同

- Alertmanager webhook 接入；
- 企业微信智能机器人：新告警推送到单聊，回复「处理 / 诊断 / 多岗协同」启动任务；
- 飞书事件回调与群机器人；
- 推送不等于建单，只有明确指令才启动多岗任务。

---

## 主要 API

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/health` | 健康检查 |
| GET | `/api/overview` | 工作台总览 |
| POST | `/diagnose` | 单岗诊断 |
| POST | `/api/team/run` | 三岗同步闭环 |
| POST | `/api/team/jobs` | 三岗异步任务 |
| GET | `/api/team/{case_id}` | 工单详情 |
| POST | `/api/team/{case_id}/approval` | 审批 |
| POST | `/api/team/{case_id}/execution` | 执行处置 |
| POST | `/api/team/{case_id}/verify-auto` | 自动采证 |
| POST | `/api/team/{case_id}/approve-execute` | 批准并执行 |
| GET | `/api/recovery/probes` | 症状与业务探针目录 |
| POST | `/api/alerts/webhook` | Alertmanager 告警接入 |
| GET | `/api/alerts/recent` | 最近告警 |
| POST | `/api/inspection/run` | 执行一次巡检 |
| GET | `/api/inspection/reports` | 巡检日报 |
| GET | `/api/capacity/disks` | 磁盘容量趋势 |
| GET | `/api/assets/status` | 首次使用状态 |
| GET / POST | `/api/assets/onboarding` | 服务器接入任务 |
| POST | `/api/assets/register` | 新服务器一次性注册 |
| POST | `/api/chat/conversations/{id}/messages/stream` | SSE 流式回答 |
| GET | `/api/agent/tools` | 工具目录 |
| POST | `/mcp/` | MCP Streamable HTTP |

购物系统 API（`/api/products`、`/api/cart`、`/api/orders`、`/shop/probe`）
见 [`deploy/microservices/README.md`](deploy/microservices/README.md)。

---

## 当前状态与限制

| 项目 | 状态 |
|---|---|
| 代码基线 | v0.3.11，冻结标签 `pre-competition-20261129-r8` |
| 购物闭环 | 商品、购物车、结算、付款页、订单与付款记录已实现 |
| 业务探针 | `/shop/probe` + `OrderBusinessDown` 已接入恢复判定 |
| 应用层故障 | 支付超时（返回 504）/ 下单 500 / 库存冲突 / 购物车延迟，容器保持在线 |
| 处置执行 | 白名单动作 + 审批 + 目标预检；真实执行取决于部署开关 |
| 恢复关单 | 要求与工单目标匹配的新鲜证据；缺证据保持打开 |
| 动作账本 | 已有基础执行审计；中断后无回执的对账闭环仍需完善 |
| 巡检 | 代码与日报已完成；连续 7 天观察未执行，不记为验收通过 |
| 工作台 | 状态总览的采集目标可展开明细，按实例显示业务名称 |
| 部署 | 单机原型；多实例、高可用、跨机房未验证 |

### 已知限制

1. **动作库较窄**：只支持 Docker 类白名单动作，主机级 `kill` / `sysctl` 仍需人工。
2. **动作结果对账不完整**：平台在命令发出后、结果落库前中断时，可能只能标记“待确认”。
3. **证据标签仍依赖模型填写**：完整度不稳定，需要继续做确定性回填。
4. **演示数据需重置**：压测流量会消耗库存；演示前必须重置商品与订单。
5. **比赛主链路待最终验收**：保持 `loadgen` 运行的条件下的付款恢复全链路，需在隔离环境完成最终验收。
6. **不是生产验收**：当前结论来自受控实验环境，不宣称生产稳定性或准确率达标。

---

## 安全约定

- 工具层默认只读；写操作必须经过白名单、预检与显式审批；
- 执行层必须显式配置 `AIOPS_SSH_HOST`，没有默认主机；
- 预算闸门在调用前拦截，不做事后算账；
- `.env`、运行工单、审计与数据库不入库；
- 服务默认只绑 `127.0.0.1`；公网访问应放在 HTTPS 与访问控制之后。

---

## 文档

- [部署与使用手册](docs/13-部署与使用手册.md)
- [购物演练环境](deploy/microservices/README.md)
- [监控栈配置](deploy/monitoring/README.md)
- [恢复验证：症状探针](docs/恢复验证-症状探针.md)
- [P0/P1：巡检日报与容量预测](docs/P0-P1-巡检与容量预测.md)
- [P1 完成记录](docs/P1-完成记录.md)
- [故障演练脚本](eval/drill/README.md)
- [项目目录清单](docs/项目目录清单.md)

---

## 版本记录

### 2026-11-29 · r8

- 真实购物闭环：商品、购物车、结算、付款页、订单查询、付款记录；
- `ms-loadgen` 改为真实购物流量，保留低频 `/work` 回归；
- `OrderBusinessDown` 业务探针接入恢复判定；
- 应用层故障开关：支付超时、支付拒绝、下单 500、库存冲突、购物车延迟；
- 压测器每轮清空购物车，避免单次结算买空库存。

### 2026-11-24 · P1 只读能力收口

- 容量预测接入巡检日报；新增 SLO、工单草稿、日志摘要接口；
- 备份任务监控标记 blocked，不伪造数据。

### 2026-11-23 · P0/P1 实验能力

- P0 独立巡检、覆盖率与三态日报；P1 磁盘容量趋势预测。

### v0.2.2 · 2026-11-11

- 企业微信智能机器人：告警推送、指令启动多岗任务、结果回传。
