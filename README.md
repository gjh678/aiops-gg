# AIOps Agent Platform · RECOVER 比赛基线

> 本文件属于比赛分支 `competition/r8`。代码与标签 `pre-competition-20261129-r8`
> 一致，仅增加比赛说明；稳定主线的 README 不包含这些内容。

**比赛基线：`pre-competition-20261129-r8` → `b1e2f16`（2026-11-29）**

**应用版本：v0.3.11**（tag `v0.3.11` → `7a20cab`，r8 的祖先提交）

**平台部署：`/root/releases/aiops-precomp-20261129-r8`**（从上述 commit 构建）

**当前状态：基线已冻结；真实执行有历史证据；带载付款恢复主链路待最终验收。**

---

## 比赛新增内容（相对 v0.3.11）

r8 相对稳定基线 v0.3.11 新增了以下比赛能力，提交范围 `1acab03..6d21e63`：

| 新增能力 | 关键入口 / 文件 | 作用 |
|---|---|---|
| 真实购物闭环 `881a628` | `deploy/microservices/app/shop.py`、`shop_ui.py`、`server.py`；`/shop`、`/api/products`、`/api/cart`、`/api/orders` | 用可操作的购物业务替代纯 `/work` 演示 |
| 结算、付款页、我的订单 `20eb6fa` | `/api/orders/draft`、`/{id}/pay`、`/{id}/cancel`；`payments` 表 | 付款成功/失败/取消，订单列表可展开商品与付款记录 |
| 业务探针 `1acab03` | `/shop/probe`、`ops/probes/business.json`、`app/business_probe.py`、`app/business_probe_worker.py` | 真实加购→结算→支付；连续 3 次通过，`degraded` 仍判失败 |
| 业务恢复判定接入 | `app/recovery.py`、`app/api/recovery_routes.py` | 业务探针结果参与工单恢复判定，不只依赖容器/告警状态 |
| 应用层故障开关 | `/admin/shop-fault` | `payment_timeout`、`payment_declined`、`order_500`、`stock_conflict`、`carts_latency`，容器保持在线 |
| 盲测与反例护栏 `1acab03`、`650ee22` | `tests/test_blind_ab.py`、一故障一工单、预算与审批超时 | 同症状不同根因的盲测，以及失败不关单的反例 |
| 真实流量与库存保护 `ecabac6`、`6d21e63` | `deploy/microservices/app/loadgen.py` | 浏览/加购/低频下单；每轮清空购物车，避免买空库存 |
| 运行开关与移动端 `e2489c7`、`0939b0a` | 工作台、移动端样式 | 分层运行开关、自动诊断按钮与移动端布局 |

配套回归包括 `tests/test_shop_flow.py`、`test_business_probe.py`、
`test_business_probe_worker.py`、`test_blind_ab.py`、`test_microservice_bench.py` 等。

> 这些是 r8 的代码新增，不是本次文档提交。稳定主线后续也合并了其中部分能力；
> 比赛以 r8 标签和 `competition/r8` 分支为准。

---

## 一、作品定义

比赛不是把现有系统演示一遍，而是新增并验证一项能力：

**Recovery Proof：可验证的受控恢复**

```text
同一业务症状
  → 系统自行取证，选对根因目标
  → 人工授权
  → 执行一个可逆动作
  → 独立业务探针验真
  → 失败禁止关单
  → 中断后可对账
```

评委看的不是“Agent 会不会说”，而是：

- 目标选得对不对；
- 证据是否指向正确目标；
- 授权后是否只执行被批准的动作；
- 恢复能不能由业务请求证明；
- 没恢复时会不会停下来。

### 三条不能混用的判断

```text
诊断正确 ≠ 修复正确
命令成功 ≠ 业务恢复
业务恢复 ≠ 平台修好的
```

评委只负责三件事：**选择场景、注入故障、审批动作**。不由人输入“订单请求失败”
再开始诊断；系统必须由业务探针失败自动触发调查。注入脚本保存答案供事后核对，
Agent 只能读取真实观测。

---

## 二、演示环境

团队自行实现的轻量 `ms-*` 购物系统，**不是 Sock Shop**。六个容器不变，
支付在 `ms-orders` 进程内模拟，不接真实支付。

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

购物闭环包含商品、购物车、结算、付款页、订单查询和付款记录。
主演示期间所有容器保持运行，不靠停容器制造症状。

### 业务探针

`ops/probes/business.json` 的 `OrderBusinessDown` 指向：

```text
http://127.0.0.1:8084/shop/probe
```

判定条件：

```text
status=ok / payment_status=paid / order_id 非空
连续 3 次通过（interval 5s，max_wait 60s）
HTTP 200 但 status=degraded 仍判失败
```

r8 中付款失败返回 **HTTP 200 + `status=degraded`**，因此不能只看状态码。

### 应用层故障，容器全部在线

```bash
# 支付超时
curl "http://127.0.0.1:8084/admin/shop-fault?mode=payment_timeout&on=1"
# 支付拒绝 / 下单 500 / 库存冲突
curl "http://127.0.0.1:8084/admin/shop-fault?mode=order_500&on=1"
# 购物车延迟
curl "http://127.0.0.1:8082/admin/shop-fault?mode=carts_latency&on=1"
# 清除
curl "http://127.0.0.1:8084/admin/shop-fault?mode=&on=0"
```

故障开关只存在进程内存，重启对应容器即清除。

---

## 三、主演示：付款突然失败

场景：所有容器都在运行，`loadgen` 持续购物，用户结算后付款失败，业务探针失败。

```text
注入 payment_timeout（ms-orders 内存态）
  → OrderBusinessDown 连续失败
  → Agent 收集证据：orders 在线，业务请求失败，指向 ms-orders
  → 人工审批
  → 平台执行 docker restart ms-orders
  → 故障开关随进程清除
  → 保持 loadgen 运行，订单探针连续通过
  → 用户重新付款，能查到对应订单和付款记录
```

备用场景：`order_500`，同样落在 `ms-orders` 内部，不靠停容器。
容器停止类场景只用于盲测或录屏，不作为主演示。主演示修的是 `ms-orders`，
验的是付款和订单；审批记录、执行回执和业务探针必须能串到同一张工单。

**当前状态：主链路仍需在“负载持续运行”的隔离环境中做最终验收。**
未验收前，只能说平台具备该流程和组件，不能声称已现场跑通。

---

## 四、同症状、不同根因的盲测

两个场景的外显症状相同：订单请求失败。注入脚本保存答案，不向 Agent 提供场景名。

| 场景 | 容器状态 | 预期修复目标 |
|---|---|---|
| A：`ms-carts` 停止 | 订单在线；购物车不可达 | `ms-carts` |
| B：`ms-redis` 停止 | 订单、购物车进程在线；购物车业务失败 | `ms-redis` |
| C：`ms-orders` 停止（备用） | 订单入口不可达；购物车在线 | `ms-orders` |

区分依据来自真实遥测：

- A/B 中订单 `/health` 应为 200；C 中订单入口不可达；
- A 中购物车不可达，B 中购物车 `/health` 为 200 但 `/work` 失败；
- Agent 必须说明哪条证据排除了另一个目标（`excluded_candidates`）。

盲测目标选择率按原始次数记录，例如 `2/2`，不包装成小样本“准确率 100%”。

---

## 五、现场交互

评委负责：

1. 随机选择故障场景；
2. 注入故障；
3. 观察系统自动发现（业务探针失败触发，不由人输入故障名称）；
4. 审批动作；
5. 观察独立探针结果；
6. 检查工单、审计和业务页面。

系统应展示：

- 真实时间戳；
- 真实容器状态；
- 证据 ID 与目标选择理由；
- 审批人、动作、目标；
- 执行前后业务探针样本；
- 失败时明确显示“未恢复”，工单保持打开。

---

## 六、验收与证据表

| 指标 | 口径 |
|---|---|
| 目标选对率 | 正确指向故障目标的比例 |
| 证据充分性 | 是否给出区分两个根因的证据 |
| 误关单数 | 业务未恢复却关单的次数，目标为 0 |
| 独立验证 | 业务探针在窗口内连续通过 |
| 动作归因 | 平台执行、人工修复、结果未知分开记录 |
| 诊断耗时 | 从告警/探针失败到给出结论 |
| Token 成本 | 单次诊断实际花费 |
| 回归测试 | 新增能力的单元与接口测试 |

数据量可以小，口径必须真实。结果表示例：

```text
主演示付款恢复：待最终验收
盲测目标选对：2/2（实际执行后填写）
假恢复误关单：0/1（实际执行后填写）
业务探针连续三次通过：以工单记录为准
中断对账：赛时新增能力验收
```

---

## 七、当前缺口（不能写成已完成）

| 能力 | 状态 |
|---|---|
| 购物闭环、付款页、购买记录 | r8 已实现 |
| 业务探针与告警触发 | r8 已接入 |
| 白名单执行、审批、目标预检 | 代码已具备；真实执行取决于部署开关 |
| 动作账本 | 已有基础执行审计；`action_id`、审批绑定、无回执对账未闭环 |
| 带载付款恢复主链路 | 待最终验收 |
| 中断后对账演示 | 待实现与验证 |
| 公网访问 | 实验环境当前为 HTTP Basic Auth，仅限受控演示 |

### 赛时 Qoder 新增任务

**任务：动作账本持久化 + 审批绑定 + 中断对账最小闭环。**

在现有 `ops/audit/actions.jsonl` 基础审计上升级，字段至少包含：

```text
action_id
case_id
asset_id
environment
target_id
command
command_hash
approval_id
approved_by
approved_at
expires_at
execution_receipt
result
unknown_reason
```

关键规则：

```text
执行前持久化 action_id 和审批绑定
得到回执后记录结果
动作结果未知时不自动重试
多实例对账可以以后做
```

验收抓一个时刻：动作已发出、平台尚未保存结果时中断。

```text
有可靠回执：展示执行结果
没有可靠回执：标记 unknown，等待对账
即使订单后来恢复：分别显示“业务已恢复”和“动作归因待确认”
保留原审批与探针记录
```

**预期产出：** 可重复的中断对账回归、赛时 commit、代码差异、测试与运行记录。
已有业务探针和购物闭环不再重复计为赛时新增。

### 测试证据归属

```text
测试结果必须来自 r8（b1e2f16）实际跑出的 pytest
注明执行时间、环境和失败数
不引用旧分支 67a7321 的 316 passed
不把它写成 r8 的测试结果
赛时新增动作账本能力单独列测试记录
```

### 赛前检查清单

```text
确认 r8 release 和 systemd 指向同一条基线
保持 ms-loadgen 运行，不用停 loadgen 换库存
重置演示商品库存，排除污染样本 C20261130-114331-b09f
用 payment_timeout 跑出一张自己的完整付款恢复工单
验证业务失败时所有容器仍在线、探针连续三次通过
准备假恢复反例和中断对账的测试脚本
准备商城/订单/工单/告警的归档与复位脚本
公网 Basic Auth 放到 HTTPS 后面，限制管理接口暴露
确定验收口径和结果表，准备预录视频兜底
```

主演示工单必须由 r8 + 带载 loadgen 真实跑出，不能引用旧分支 `67a7321`
的演练记录或 `316 passed`。

---

## 八、比赛边界

- 隔离环境，不接生产系统；
- 人工审批，只做一个可逆动作；
- 只操作已登记的实验容器；
- 不把演练记录写成真实修复；
- 不把人工恢复写成平台自动执行；
- 预录视频只做兜底，不代替现场诊断；
- 不宣称生产稳定运行、自动修复上线或准确率达标。

### 比赛不要做

```text
不要拆三个自治 Agent
不要换 LangGraph
不要做完整首启向导
不要做 Zabbix 全量适配
不要做生产级多租户
不要用预生成结果冒充现场诊断
不要把版本号或旧分支 67a7321 当成比赛基线
不要把 UI 当成主要成果
```

---

## 九、快速开始

```bash
# 比赛分支（代码等于 r8）
git clone https://github.com/gjh678/aiops-gg.git aiops
cd aiops
git switch competition/r8

# Python 环境
python -m venv .venv
source .venv/bin/activate          # Windows: .venv/Scripts/activate
pip install -r requirements.txt

# 配置（.env 不入库）
cp .env.example .env
# 填入 LLM_API_KEY；生成 ACCESS_TOKEN

# 启动平台
uvicorn app.main:app --host 127.0.0.1 --port 8000
curl http://127.0.0.1:8000/health

# 启动购物环境
cd deploy/microservices
docker compose up -d
curl http://127.0.0.1:8084/shop/probe

# 运行测试
cd ../..
pytest -q
```

演示前重置库存与订单：

```bash
curl "http://127.0.0.1:8084/admin/shop-reset?confirm=1"
curl "http://127.0.0.1:8083/admin/shop-reset?confirm=1"
```

不要使用已确认的污染工单样本进行演示；环境复位后重新跑一条自己的工单。

---

## 十、架构

```text
HTTP 层        app/             FastAPI、鉴权、工作台、业务探针工作器
编排层        team/            三岗状态机、工单、证据审计
内核层        agent/           ReAct 循环、终止判定、轨迹
模型层        llm/             模型适配与成本账本
能力层        tools/ rag/       只读工具、知识库、MCP
数据层        Prometheus       指标与告警
              ops/alerts/      告警
              ops/tickets/     工单
              ops/probes/      业务探针
              ops/audit/       执行审计
```

详细目录、API 与部署说明见稳定主线的 README 和
[`deploy/microservices/README.md`](deploy/microservices/README.md)。

---

## 十一、安全与材料

- 不提交 `.env`、真实工单、审计日志、数据库和密钥；
- 演示结果只引用本次提交对应的工单、回执、探针样本和测试输出；
- 公网展示前使用 HTTPS 和独立访问控制；
- 任何“已修复”结论必须能对应到具体 `case_id` 和业务证据。
