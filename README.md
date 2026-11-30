# AIOps Agent Platform

> 一个能自己取证、自己给结论、并用自己的结论接受检验的运维智能体平台。
>
> 核心不在于它说了什么，而在于：**每一条结论都能追到证据，每一次处置都要过审批，每一次关单都要过客观采证。**

**应用版本：v0.3.11**（2026-11-27）；主分支已包含真实购物闭环、付款页、购买记录与业务探针

自研 ReAct 内核 + 三岗协同状态机 + 症状探针采证 + 可插拔工具层，回答三个问题：
**它怎么想的？它说的对不对？它花了多少钱？**

---

## 这是什么

一个面向微服务故障的 **AIOps 智能诊断与受控处置原型**。

它接在现有监控之上，接收告警、组织诊断、收集证据、生成处置方案，并把写操作收敛到人工审批和症状验证；它不负责采集监控数据。

```text
告警接入 → 三岗协同 → 证据链 → 处置方案 → 人工审批 → 执行/验证 → 工单复盘
```

它解决的不是“监控有没有数据”，而是：

- 故障根因是什么，证据够不够；
- 处置方案是否安全、是否可以审计；
- 模型说“好了”之后，如何用客观症状确认真的恢复；
- 一次诊断消耗了多少 Token、花了多少钱。

### 它不是什么

- 不是通用聊天机器人；
- 不是 APM / 指标采集平台；
- 不是无人值守的自动修复平台；
- 当前是单机可运行原型，不是开箱即用的企业高可用产品。

### 适合谁

- 想把 LLM 接入运维流程，但不想让模型直接乱执行命令的团队；
- 需要可追溯诊断证据、工单和审批闭环的值班场景；
- 学习 ReAct、多智能体编排、MCP、RAG 和 AI 应用工程化的开发者。

### 购物闭环与业务探针（v0.3.11）

仓库包含一套自研的轻量 `ms-*` 购物系统，用于验证“进程正常但业务失败”的恢复判断。
六个容器保持不变，支付在 `ms-orders` 进程内模拟，不接真实支付。

- 购物链路：商品 → 购物车 → 结算 → 付款页 → 订单/付款记录；
- 业务探针：`OrderBusinessDown` 请求 `/shop/probe`，执行真实加购、结算、支付与清理；
- 判定口径：响应内容正确且连续 3 次通过；HTTP 200 但 `status=degraded` 仍判失败；
- 应用层故障：支付超时、支付拒绝、下单 500、库存冲突、购物车延迟，容器保持在线。

详细拓扑、API 与重置方式见
[`deploy/microservices/README.md`](deploy/microservices/README.md)。

## 一键部署

原生 Linux（venv + systemd）：

```bash
cd aiops
cp .env.example .env
# 编辑 .env，至少填写 LLM_API_KEY；ACCESS_TOKEN 可由脚本生成

sudo env RUN_USER=root PORT=8000 \
  bash scripts/install_native_one_click.sh
```

Docker：

```bash
cd aiops
cp .env.example .env
# 编辑 .env

bash scripts/install_one_click.sh
```

部署脚本不会自动填写模型 Key，也不会自动配置 Nginx、TLS 和监控组件。完整步骤见：

- [部署与使用手册](docs/13-部署与使用手册.md)
- [购物环境与业务探针](deploy/microservices/README.md)
- [项目目录清单](docs/项目目录清单.md)
- [公开前检查清单](docs/公开前检查清单.md)
- [P0/P1：巡检日报与磁盘容量预测](docs/P0-P1-巡检与容量预测.md)
- [P0/P1 收口记录](docs/P1-完成记录.md)

## 用户怎么用

1. 打开工作台，查看总览、抓取目标和 firing 告警；
2. 选择一条告警，或在输入框描述故障现象；
3. 发起三岗诊断，查看根因、证据和处置方案；
4. 涉及写操作时，先人工审批；
5. 执行后看症状验证，验证通过再关单；
6. 在工单和复盘报告中回看整条链路。

普通用户不需要看代码，只需要做两件事：**提供告警/问题，做审批决策**。

---

## 当前状态（2026-11-29）

| 指标 | 当前值 |
|---|---|
| 应用版本 | **v0.3.11**（主分支含购物闭环/付款记录/业务探针） |
| 核心代码 | **约 15,000 行**（9 个业务模块 + 4 个采集面适配） |
| 单元测试 | 以当前提交实际运行的 `pytest -q` 为准，不在文档中固化历史通过数 |
| 采集目标 | **16 个**（2 主机 + 4 服务 + 1 网络设备 + 7 探测 + 1 自抓 + 1 故障靶子） |
| 资产类型 | 主机 2 台、网络设备 1 台（模拟交换机，SNMP if_mib） |
| 数据源 | Prometheus / Loki / Docker / SSH / SNMP / blackbox 探测 |
| 进程托管 | systemd `aiops-platform`（enabled + Restart=always，重启自恢复实测） |
| 线上工单 | **43 张**（42 张闭环 / 1 张中止） |
| 接入告警 | **58 条**（真实 Alertmanager webhook） |
| RAG 检索 MRR | **0.947**（66 题，hybrid + rerank） |
| 系统助手 | **多租户私有知识 + 文档引用 + SSE 流式 + 运行时/告警/工单上下文** |
| 购物闭环 | 商品、购物车、结算、付款页、订单查询与付款记录 |
| 业务探针 | `OrderBusinessDown` → `/shop/probe`，连续 3 次通过才算恢复 |
| 知识库 | 公共 `docs/` 只读 + 租户私有 `kb.db`；按 `tenant_id` 隔离 |
| P0 巡检日报 | `/inspection`；10 个冻结对象；覆盖正常/异常/观测缺失；每日 08:30 调度 |
| P1 容量预测 | `/api/capacity/disks`；基于 node_exporter 6h 趋势预测 7 天 |
| P1 服务 SLO | `/api/p1/slo/check`；多次 HTTP 探测，区分 healthy/degraded/anomaly/missing |
| P1 工单草稿 | `/api/p1/ticket-draft`；只生成草稿，不调用外部工单系统 |
| P1 日志摘要 | `/api/p1/logs/analyze`；受限 Docker logs，脱敏后输出 |

> 工单数、告警数、采集目标数等为 2026-11-23 的历史记录；新增功能与最新结果以当前提交实际运行情况为准。

### 状态总览

<p align="center"><img src="docs/assets/screenshots/01-dashboard.png" alt="AIOps 状态总览" width="960"></p>
<p align="center"><sub>状态总览：资源曲线、平台健康度、工单与告警统计、当前模型和 Token 预算。</sub></p>

### 研究技术路线

<p align="center"><img src="docs/assets/thesis/fig9-research-roadmap.png" alt="研究技术路线 W1-W12" width="960"></p>
<p align="center"><sub>论文图：从项目骨架、工具层、ReAct 内核到三岗协同和消融实验的 W1–W12 路线。</sub></p>

---

## 核心能力

### 1. 三岗协同 + 显式审批状态机

```text
调度岗（分级/派单） → 诊断岗（取证/定根因） → 处置岗（分级方案）
→ 人工审批 → 执行 → 待验证 → 客观采证 → 关单
```

「命令返回成功」和「故障已恢复」在代码里是两个不同的事实。`executing` 只能迁移到
`verifying`，而 `verifying → closed` 必须携带验证依据；空对象会被直接拒绝（HTTP 422）。

<p align="center"><img src="docs/assets/screenshots/02-multi-agent.png" alt="多岗协同工作台" width="960"></p>
<p align="center"><sub>多岗协同：调度岗 → 诊断岗 → 处置岗的工作流状态与工单队列。</sub></p>

<p align="center"><img src="docs/assets/thesis/fig2-three-role-workflow.png" alt="三岗协同与工单状态机" width="960"></p>
<p align="center"><sub>论文图：三岗协同流程、人工审批、受控执行与验证闭环。</sub></p>

### 2. 症状探针，而不是告警状态

第一版采证只查告警是否还在 firing，结果被 `rate(...[2m])` / `increase(...[10m])`
的窗口拖死。现在每条规则配一个症状探针，直接查「故障是否还在发生」的即时指标；
探针阈值从告警规则表达式自动解析，避免硬编码阈值与规则漂移。

<p align="center"><img src="docs/assets/screenshots/05-alert-center.png" alt="告警中心" width="960"></p>
<p align="center"><sub>告警中心：告警列表、详情、处理状态，以及一键发起诊断的上下文。</sub></p>

### 3. 证据五标签 + 结论引用约束

诊断结果落盘前统一审计，每条证据补齐：

```text
metric / value / unit / source / at / raw_ref
```

每条 finding 必须引用真实存在的 evidence id；引用不到真实证据的结论会被移入
`unverified`，并写入 `evidence_quality`。页面证据抽屉直接展示标签完整度。

<p align="center"><img src="docs/assets/thesis/fig3-evidence-chain.png" alt="证据链" width="960"></p>
<p align="center"><sub>论文图：证据五标签、finding 引用校验与 verified / unverified 分流。</sub></p>

### 4. 高置信度误报自动关单

只有同时满足以下条件，才允许跳过人工审批：

```text
root_cause = none
confidence >= 0.9
remediation.steps = []
至少 1 条五标签完整证据
无悬空证据引用
```

自动关单仍走完整状态机，并生成复盘记录；证据不足时退回人工审批。

### 5. 白名单执行 + 显式执行目标

处置动作只允许 `docker restart/start/stop` 等白名单命令；执行层必须显式配置
`AIOPS_SSH_HOST`，没有默认主机。模型输出的处置命令禁止 `||`、`&&`、`|`、`;`
和重定向，兜底方案必须拆成独立步骤。

### 6. ReAct 内核的四个工程化改造

- 四重终止条件：结论产出 / 步数上限 / 预算耗尽 / 重复动作
- 重复动作检测：动作 + 参数指纹去重
- 观测压缩：摘要进上下文，原始数据落盘按需回读
- 可回放 Step：thought / action / 参数 / 观测 / token / 成本

### 7. RAG + MCP + 成本账本

- 知识库：vector / BM25 / hybrid / rerank 四路对照，66 题评测集
- MCP：独立进程、标准协议，外部客户端可列出并真实调用工具；支持 `--scope asset:...` 作用域，越权对象静默过滤（默认拒绝）
- 成本：调用前预算闸门，按次记账，不做事后算账

<p align="center"><img src="docs/assets/screenshots/03-model-config.png" alt="模型配置" width="960"></p>
<p align="center"><sub>模型配置：Provider、模型发现、Key 配置状态与连接测试；截图中的服务器命令区域已隐藏。</sub></p>

### 8. 四类采集面 + 日志，判活口径不混用

| 采集面 | 抓取器 | 能回答的问题 | 误用会怎样 |
|---|---|---|---|
| 主机指标 | node-exporter | 机器累不累（CPU/内存/磁盘） | 拿它判服务存活会漏"端口 502" |
| 服务指标 | 业务 `/metrics` | 服务自己的计数器 | 拿它判机器存活会漏"整机掉电" |
| 网络设备 | snmp_exporter (if_mib) | 接口 up/down、错包、流量 | 设备没有 node-exporter，硬抓必假告警 |
| 黑盒探测 | blackbox (ICMP/TCP) | 通不通、多快 | `up` 只表示"能抓到指标"，不等于业务可用 |
| 日志 | promtail → Loki | 报错文本、异常起点 | 只靠指标会答"为什么"时无据可引 |

四类目标全部由 `ops/assets/assets.json` 单一事实源渲染 file_sd；`kind=network` 的资产不会被渲染进 `hosts.json`。

### 9. 系统助手（v0.2.1，v0.2.2 接入企微）

工作台左侧新增「系统助手」，把平台文档、当前系统状态和运维建议放到同一个可追溯的对话入口：

- 多会话历史：会话与消息落 SQLite（`ops/state/chat.db`），刷新或重启不丢；
- 文档引用：回答基于 `docs/` 与 `rag/corpus` 的轻量检索，右侧展示命中的文档、章节和片段；
- 运行时观测：可读取本机负载/内存/磁盘、LISTEN 端口、Prometheus 目标和当前告警，并支持按问题检测指定本机端口；
- 告警与工单上下文：每次请求读取最近告警和工单摘要；问题里带告警 ID 或 `C...` 工单号时，自动展开对应详情；
- 流式回答：`/messages/stream` 通过 SSE 逐段返回，前端按 token 追加渲染；
- 会话管理：支持删除单个会话、清空全部会话；
- 可读性布局：会话栏和引用栏固定宽度，聊天区左右边缘各有一个独立按钮，分别收起/展开会话栏和引用栏，聊天区自动占满剩余空间；
- 边界明确：只读问答，不执行命令、不改配置、不泄露 Key；没有资料时明确标注“通用建议”；
- 当前限制：PDF/Word 解析和私有知识库上传已接入；企业 Wiki 页面、向量检索/rerank 仍属于 P3，当前私有检索使用 BM25。

<p align="center"><img src="docs/assets/screenshots/04-system-assistant.png" alt="系统助手" width="960"></p>
<p align="center"><sub>系统助手：多会话历史、消息区、引用来源和固定宽度的两侧栏。</sub></p>

### 10. 多租户知识库（P1/P2）

公共知识和客户私有知识分开存储、分开检索：

- 公共知识：`docs/` + `rag/corpus/`，所有租户只读；
- 私有知识：`ops/state/kb.db` + `ops/state/kb_uploads/<tenant_id>/`；
- 身份：访问令牌只保存 SHA-256 摘要，服务端解析出 `tenant_id + user_id`；
- 上传：Markdown / 文本 / PDF / Word；
- 检索：先按 `tenant_id` 过滤，再合并公共与私有引用，不能先召回全量再靠提示词隔离；
- 管理：`scripts/create_tenant.py` 创建租户，前端知识库页面上传和删除文档。

<p align="center"><img src="docs/assets/thesis/fig10-multitenant-kb-architecture.png" alt="多租户知识库架构" width="960"></p>
<p align="center"><sub>P1 架构：身份解析 → 公共/私有双层检索 → 带来源引用；租户边界在检索前生效。</sub></p>

### 11. 流式回答与自动上下文

- SSE：`POST /api/chat/conversations/{id}/messages/stream` 返回 `meta → token → done`；
- 前端收到 token 就逐段追加，形成真正的打字机效果；
- 告警/工单：每次回答前读取最新 `alerts.jsonl` 和 `tickets/*/case.json`，不需要手动上传；
- 工单详情：问题包含告警 ID 或 `C...` 工单号时自动展开。

<p align="center"><img src="docs/assets/thesis/fig11-sse-streaming.png" alt="SSE 流式时序" width="960"></p>
<p align="center"><sub>流式链路：FastAPI 不等待整段回答，模型每返回一段就通过 SSE 推给浏览器。</sub></p>

<p align="center"><img src="docs/assets/thesis/fig12-ops-auto-context.png" alt="告警与工单自动上下文" width="960"></p>
<p align="center"><sub>告警/工单上下文：落盘记录 → 请求时读取 → 注入模型，不依赖人工上传。</sub></p>

### 12. Tool / Expert / Trace

借鉴 DataBuff 的 AI 原生思路，系统助手不再把所有数据直接塞进 Prompt，而是先经过一个轻量 Tool 运行时：

- **Expert 路由**：按问题选择 `ops_expert` / `runtime_expert` / `knowledge_expert` / `general_expert`；
- **Tool 注册表**：`runtime_observe` 读取服务器快照，`alert_ticket_context` 读取告警/工单；
- **Trace**：每次回答记录工具名、状态、耗时，随 SSE `meta/done` 返回，前端显示“工具：runtime_observe 524ms…”；
- 当前工具全部只读，已注册运行时快照、指标、日志、拓扑、告警、工单，并通过 MCP 和聊天 Trace 复用同一套注册表。

---

## 架构

```text
HTTP 层        app/             FastAPI 路由、鉴权、配置、结构化日志、工作台
编排层        team/            三岗状态机、角色提示词、工单持久化、证据审计
内核层        agent/           ReAct 循环、终止判定、上下文策略、轨迹记录
              kernel/aiops/    领域模型、fixture runner、轨迹结构
模型层        llm/             协议抽象、OpenAI 兼容客户端、成本账本
能力层        tools/ rag/       只读工具、知识库检索、MCP 出口
              mcp_servers/
数据层        Prometheus       指标与告警
              tickets/         工单 JSON（审计）
              ops/alerts/      告警 JSONL（接入）
              evidence/        原始观测落盘
```

<p align="center"><img src="docs/assets/thesis/fig1-system-architecture.png" alt="AIOps 系统总体架构" width="960"></p>
<p align="center"><sub>论文图：数据源 → 接入与归一化 → 智能诊断 → 处置与治理 → 输出评测的分层架构。</sub></p>

---

## P0/P1 实验能力

### P0：独立巡检与日报

新增一套不依赖 Supervisor 和三岗 Agent 的确定性巡检闭环：

```text
冻结检查对象 → 定时采集 → 覆盖率统计 → 异常/观测缺失 → 有证据日报
```

- 支持 Prometheus / HTTP / Docker 三类检查；
- `healthy` / `anomaly` / `missing` 三态，不把无样本当成健康；
- 同一 `scope + window_date + task_type` 只保留一份当前日报；
- 执行尝试与正式日报分表记录，重复触发可追溯；
- 模型不可用时仍发布确定性数据和 `evidence_id`；
- 页面入口：`/inspection`；
- 当前实验环境已验证：10/10 覆盖率、`ms-carts` 不可达时 3 个异常、指标缺失时 1 个 `missing`。

### P1：磁盘容量趋势预测

复用现有 node_exporter 指标，不新增采集器：

```text
node_filesystem_avail_bytes + predict_linear(...[6h], 7d)
```

输出已用比例、日增长量、预计可用天数和 `critical / warning / ok / unknown` 分级。只读预测，不执行清理或扩容。

```bash
curl "http://127.0.0.1:8000/api/capacity/disks?horizon_days=7" \
  -H "X-Access-Token: $ACCESS_TOKEN"
```

当前实验环境根分区已用约 26.62%，7 天预测无容量告警；这只是短期趋势，不是生产容量规划。

### P1：服务 SLO、工单草稿与日志摘要

这些能力都是只读的，不执行修复，也不自动关单：

```text
POST /api/p1/slo/check
POST /api/p1/ticket-draft
POST /api/p1/logs/analyze
```

- SLO：连续多次 HTTP 探测，输出可用性、错误率、平均/最大延迟和 `evidence_id`；
- 工单草稿：把告警、现象、根因假设、待确认项和证据整理成结构化草稿；
- 日志摘要：只读取指定容器的受限日志，脱敏 Token/密码/Authorization 后输出错误模式；
- 备份任务监控：**blocked**，当前没有可靠备份任务数据源，不伪造“备份成功”。

---

## 快速开始

```bash
# 1. 建环境
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. 配置
cp .env.example .env
# 填入 LLM_API_KEY（DeepSeek / 通义 / Moonshot 任一）
# 生成一个 ACCESS_TOKEN，作为 API 鉴权

# 3. 起服务
uvicorn app.main:app --host 127.0.0.1 --port 8000
# 长期跑用 systemd（开机自启 + 崩溃拉起）：
#   sudo bash scripts/install_systemd.sh

# 4. 验证
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/tools
```

运行测试：

```bash
pytest -q
# 以当前提交的实际结果为准；MCP 相关用例需安装 mcp 后运行
```

### 单岗诊断

```bash
curl -X POST http://127.0.0.1:8000/diagnose \
  -H "Content-Type: application/json" \
  -H "X-Access-Token: $ACCESS_TOKEN" \
  -d '{"query":"监控告警：主机 CPU 持续 90% 以上","max_steps":8}'
```

### 三岗闭环

```bash
curl -X POST http://127.0.0.1:8000/api/team/run \
  -H "Content-Type: application/json" \
  -H "X-Access-Token: $ACCESS_TOKEN" \
  -d '{"query":"监控告警：InstanceDown demo-unreachable"}'
```

### 打开值班台

```bash
# 浏览器打开 http://127.0.0.1:8000/
```

首页由后端直接托管，不依赖前端构建工具。展示 CPU / 内存 / 磁盘 / 运行时长、
抓取目标健康、firing 告警，每 10 秒自动刷新。数据来自 `GET /api/overview`，
后端自己查 PromQL 聚合，不嵌 Grafana。

### 开启自动执行（可选）

```bash
AIOPS_ALLOW_EXECUTE=1
AIOPS_SSH_HOST=127.0.0.1     # 必须显式声明，执行层没有默认主机
```

只对白名单动作生效；`kill` / `sysctl` / `rm` 等主机级动作仍会拒绝。

---

## 主要 API

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/health` | 健康检查 |
| GET | `/api/overview` | 值班台总览 |
| POST | `/diagnose` | 单岗诊断 |
| POST | `/api/team/run` | 三岗同步闭环 |
| POST | `/api/team/jobs` | 三岗异步任务 |
| GET | `/api/team/{case_id}` | 工单详情 |
| POST | `/api/team/{case_id}/approval` | 审批 |
| POST | `/api/team/{case_id}/execution` | 执行处置 |
| POST | `/api/team/{case_id}/verify-auto` | 自动采证 |
| POST | `/api/team/{case_id}/approve-execute` | 一键批准 + 执行 + 自动关单 |
| POST | `/api/inspection/run` | 执行一次 P0 巡检 |
| GET | `/api/inspection/reports` | 当前/历史巡检日报 |
| GET | `/api/inspection/reports/{report_id}` | 单份巡检日报详情 |
| GET | `/api/inspection/attempts` | 巡检执行尝试记录 |
| GET | `/api/capacity/disks` | 磁盘容量趋势预测 |
| POST | `/api/p1/slo/check` | 服务 SLO / 异常检测 |
| POST | `/api/p1/ticket-draft` | 生成工单草稿（不建单） |
| POST | `/api/p1/logs/analyze` | Docker 日志只读摘要 |
| POST | `/api/alerts/webhook` | Alertmanager 告警接入 |
| GET | `/api/alerts/recent` | 最近告警 |
| GET / POST | `/api/chat/conversations` | 列出 / 新建会话 |
| GET / DELETE | `/api/chat/conversations/{id}` | 读取 / 删除单个会话 |
| POST | `/api/chat/conversations/{id}/messages` | 发送消息并获得带引用的回答 |
| POST | `/api/chat/conversations/{id}/messages/stream` | SSE 流式回答 |
| GET | `/api/agent/tools` | 工具目录（含只读标记） |
| GET | `/api/agent/audit` | 当前租户最近工具调用审计 |
| GET / POST | `/api/kb/wiki` | 列出 / 新建 Wiki 草稿 |
| POST | `/api/kb/wiki/{id}/publish` | 发布 Wiki 并进入私有检索 |
| POST | `/api/kb/wiki/generate` | 用当前模型生成 Wiki 草稿 |
| GET / POST | `/api/assets/onboarding` | 列出 / 创建服务器接入任务 |
| GET | `/api/assets/status` | 首次使用状态（资产数、模型是否配置） |
| GET | `/api/assets/onboard-script` | 下载新服务器接入脚本（公开） |
| POST | `/api/assets/register` | 新服务器凭一次性 token 自注册（公开） |
| POST | `/api/feishu/events` | 飞书自建应用事件回调（公开） |
| GET | `/api/feishu/status` | 飞书应用/群机器人配置状态 |
| POST | `/mcp/` | MCP Streamable HTTP 工具入口 |

### Agent 工具层（2026-11-10）

- 工具注册表覆盖运行时快照、PromQL、Loki、采集目标、告警、工单、拓扑；
- 聊天先做 Expert 路由，再按问题按需调用工具，并把 `tool_calls` 写入消息与审计表；
- 工具审计按 `tenant_id / user_id / role` 隔离，入口见 `/api/agent/audit`；
- MCP 工具通过 `/mcp/` 暴露，只读，越权资产由作用域过滤；访问时需带
  `X-Access-Token` 或 `Authorization: Bearer <ACCESS_TOKEN>`（未配置 ACCESS_TOKEN 时仅适合本地开发）；
- Wiki 支持草稿 → 发布 → 进入私有检索；`KB_VECTOR_ENABLED=true` 且 embedding 可用时，
  私有召回会叠加向量结果，失败自动回退 BM25，不做伪向量。

### 新服务器一键接入（2026-11-11）

1. 在 `/assets` 页面填写 `asset_id / hostname / mgmt_ip`，生成一条安装命令；
2. 在新服务器执行命令，脚本安装 `node_exporter`、创建 systemd 服务、校验 `/metrics`，
   再用一次性 token 调 `/api/assets/register`；
3. 注册成功后写入 `assets.json`，重建 `ops/assets/targets/*.json`，Prometheus 30 秒内自动发现；
4. 注册 token 只存摘要、单次有效，平台主 `ACCESS_TOKEN` 不发给新服务器。

脚本参数、NAT/frp 场景和防火墙说明见 `scripts/onboard_server.sh` 顶部注释。

新用户首次打开 Workbench 会看到三步引导：接入服务器 → 确认模型 → 用助手提问；
首次引导只在没有资产时出现，资产接入完成后展示一次板块导览。空资产目录是合法状态，
不会被 `/api/assets` 当成配置错误。

如果要制作“全新安装”的发布包，用空模板作为初始资产目录：

```bash
cp ops/assets/assets.empty.json ops/assets/assets.json
```

### 飞书接入（2026-11-11）

**告警推送到群**：在飞书群添加「自定义机器人」，填到：

```env
FEISHU_WEBHOOK=https://open.feishu.cn/open-apis/bot/v2/hook/...
FEISHU_SECRET=签名校验密钥（未开启可留空）
```

Alertmanager 调 `POST /api/alerts/webhook` 后，告警会落库并推送到群；
`POST /api/alerts/test` 可测试通道。

**聊天机器人**：在飞书开放平台创建企业自建应用，开启 `im:message` 权限，
事件订阅地址填：

```text
https://<你的公网域名>/api/feishu/events
```

然后配置：

```env
FEISHU_APP_ID=
FEISHU_APP_SECRET=
FEISHU_VERIFICATION_TOKEN=
# 飞书开启加密事件时填写，否则留空
FEISHU_ENCRYPT_KEY=
```

飞书回调需要公网 HTTPS（建议反向代理）；收到 `im.message.receive_v1` 后会调用
同一个 AIOps 助手并把回答发回群聊/单聊，同一 `message_id` 会去重。

### 企业微信智能机器人

企业微信「智能机器人」使用 WebSocket 长连接，不是回调 URL。桥接服务在：

```text
integrations/wecom-bot/
```

按 `integrations/wecom-bot/README.md` 填入 `WECOM_BOT_ID` / `WECOM_BOT_SECRET`
后启动；它会把企微消息转给同一个 AIOps 助手并回复。

v0.2.2 起，桥接服务默认轮询 `GET /api/alerts/recent`，新 `firing` 告警会自动推送到
指定单聊；你回复「处理」/「诊断」/「多岗协同」后，桥接调用
`POST /api/team/jobs` 启动多岗协同，并轮询工单状态，完成后把根因、处置方案和
工单状态发回单聊。企微群机器人 webhook 仍用于群告警，配置项为 `WECOM_WEBHOOK`，
测试接口为 `POST /api/alerts/test/wecom`。

桥接状态会持久化到 `WECOM_BOT_STATE_PATH`，重启后恢复最近告警和运行中的任务；
本地 `GET /health` 返回认证状态、最近告警和活动工单，`wecom-bot.service` 已准备
systemd 运行配置。2026-11-12 已在云端安装 Node.js 22，执行
`systemctl enable --now wecom-bot` 后由 systemd 托管，不再依赖会话进程。

桥接任务会带 `source=wecom`，三岗控制台可通过 `GET /api/team/jobs?source=wecom`
发现企微发起的任务；页面实时进度是可选增强，不影响核心告警与结果回传。

<p align="center"><img src="docs/assets/thesis/fig13-wecom-alert-architecture.png" alt="企业微信告警 → 多岗协同闭环架构" width="960"></p>
<p align="center"><sub>企微告警闭环：Alertmanager → AIOps 告警接入 → 企微单聊 → 多岗编排 → 结果回传。</sub></p>

<p align="center"><img src="docs/assets/thesis/fig14-wecom-conversation-flow.png" alt="企业微信告警 → 多岗协同时序" width="960"></p>
<p align="center"><sub>端到端时序：推送不等于建单，只有收到明确指令才启动多岗任务；失败也回传原因。</sub></p>

<p align="center"><img src="docs/assets/thesis/fig15-alert-action-principles.png" alt="告警 → 行动：入口极简，边界清晰，结果可追溯" width="960"></p>
<p align="center"><sub>设计理念：入口极简、边界清晰、结果可追溯；先保证可控，再提高自动化率。</sub></p>

---

## 评测与演练数据

<p align="center"><img src="docs/assets/thesis/fig5-experiment-design.png" alt="实验设计" width="960"></p>
<p align="center"><sub>论文图：30 个案例 / 三组对比 / 450 次回放的实验设计。</sub></p>

### 检索评测

| 策略 | MRR | 说明 |
|---|---:|---|
| vector | 0.812 | 纯向量 |
| BM25 | 0.744 | 纯关键词 |
| hybrid | 0.903 | RRF 融合 |
| **hybrid + rerank** | **0.947** | 最终采用 |

66 题（关键词型 27 / 语义型 39），语料 123 个 chunk，top_k = 3。

<p align="center"><img src="docs/assets/thesis/fig7-rag-comparison.png" alt="检索策略对比" width="960"></p>
<p align="center"><sub>论文图：向量、BM25、hybrid、hybrid + rerank 的 MRR 对比。</sub></p>

### 第一轮真实演练（10 条低危）

| 指标 | 值 |
|---|---:|
| 注入成功率 | 10/10 = 100% |
| 告警覆盖率 | 8/10 = 80% |
| 诊断准确率 | 6/8 = 75% |
| 闭环率 | 5/8 = 62.5% |
| 自动化执行率 | 0% |

暴露的问题：3 张工单卡在「已批准」，原因是采证窗口与规则恢复窗口不匹配。

### 第二轮回归（4 个代表性场景）

| 指标 | 值 |
|---|---:|
| 注入成功率 | 4/4 = 100% |
| 告警覆盖率 | 4/4 = 100% |
| 诊断准确率 | 3/4 = 75% |
| 自动采证 / 关单 | 4/4 = 100% |
| 平台自动执行率 | 1/4 = 25% |
| 平均诊断耗时 | 70s |

首轮卡住的 `IowaitHigh` / `ContextSwitchHigh` / `OOMKillDetected` 全部关单。
`instance_down` 由平台自主执行 `docker restart demo-unreachable`，`exit_code=0`，
探针 `min(up) >= 1` 连续两次通过，10.1 秒后关单。

<p align="center"><img src="docs/assets/thesis/fig8-drill-results.png" alt="两轮故障演练结果" width="960"></p>
<p align="center"><sub>论文图：两轮真实故障演练的告警覆盖率、诊断准确率、闭环率和自动执行率。</sub></p>

---

## 文档

- [论文素材整理](docs/aiops-paper-material.html)（下载后用浏览器打开）
- [第二轮演练报告](docs/reports/演练报告-round2-2026-11-04.md)
- [系统助手与自动诊断](docs/08-系统助手与自动诊断.md)
- [多租户知识库与身份隔离](docs/09-多租户知识库.md)
- [企业微信告警协同](docs/10-企业微信告警协同.md)
- [监控栈配置说明](deploy/monitoring/README.md)
- [故障演练脚本说明](eval/drill/README.md)
- [P0/P1：巡检日报与磁盘容量预测](docs/P0-P1-巡检与容量预测.md)

## 目录结构

```text
app/                 HTTP 层：FastAPI 入口、路由、配置、日志、值班台
  api/               告警 / 恢复 / 三岗接口
  recovery.py        症状探针与规则阈值解析
  workflow.py        状态机与审计轨迹
agent/               ReAct 内核：循环、可回放结构、提示词
team/                三岗编排、证据审计、角色提示词、工单存储
kernel/aiops/        领域模型、fixture runner、轨迹
llm/                 模型适配、OpenAI 兼容客户端、成本账本
tools/               只读工具：Prometheus / Docker / 主机 / 知识检索
rag/                 知识库检索与评测
mcp_servers/         MCP 封装
deploy/monitoring/   Prometheus / Alertmanager / Grafana / node-exporter
deploy/microservices/ 自研轻量 6 服务购物系统（非 Sock Shop）
deploy/archive/      旧版独立监控/日志/chaos 配置，仅历史参考
eval/drill/          真实故障注入与演练驱动
tests/               294 项非 MCP 单测（P0/P1 收口）
docs/                设计文档、演练报告、论文素材
  experiments/        viewer.html / wb.html 离线实验版本
legacy/              旧版多岗实现，本地留档，不提交 Git
```

---

## 设计取舍

**1. 不用 LangChain 的 AgentExecutor 当主循环。**
黑盒，出问题查不进去，也学不到东西。内核自己写，才有资格谈终止条件、上下文策略、成本控制。

**2. 多智能体不是起点，但三岗协同是必要的。**
单 agent 无法同时承担「判断根因」和「决定怎么修」；三岗把对抗性做进流程，同时保留
`/diagnose` 与 `/api/team/run` 两个入口，为消融实验提供对照组。

**3. 观测只放摘要，原始数据落盘。**
工具返回先压缩再进上下文，上下文占用从 O(数据量) 降到 O(结论数)；原始观测可回读、可审计。

**4. 验证与执行分离。**
出方案的、执行动作的、判断结果的不应该是同一个 agent。症状探针由代码执行，模型不参与判定。

**5. 自动关单必须有证据门槛。**
「模型说无故障」不等于「可以关单」。没有至少一条五标签完整证据，就退回人工。

---

## 已知限制与下一步

1. **动作库仍偏窄**：白名单只有 Docker 类动作，主机级 `kill` / `sysctl` 仍需要人工执行。
2. **OOM 根因仍会判错**：会观测组件当成故障对象，需要补 cgroup 的 `memory.events` / `memory.max` 证据。
3. **证据标签依赖模型填写**：实测完整度平均 79%，需要从工具真实观测做确定性回填。
4. **实验版微服务栈已部署，生产拓扑未覆盖**：当前使用自研轻量购物系统（frontend / carts / catalogue / orders / redis / loadgen），
   不是 Sock Shop；完整企业微服务拓扑、多主机和跨机房仍未验证。
5. **P0 七天观察未执行**：P0 巡检代码和日报已完成，但连续 7 天运行和人工晨检价值验证已跳过，
   不能记作 P0 已验证通过。
6. **消融实验未跑**：`eval/ablation.py` 已就绪，还需要单岗 vs 三岗、上下文策略、知识库有无的对照数据。
7. **私有向量召回需单独配置**：`KB_VECTOR_ENABLED` 默认关闭；当前环境只有对话模型，没有独立 embedding Key，
   因此生产默认走 BM25。配置可用的 embedding 服务和 `EMBEDDING_MODEL` 后会自动叠加向量召回，失败自动回退。

---

## 2026-11-29：购物闭环与业务探针

- 真实购物闭环：商品、购物车、结算、付款页、订单查询、付款记录；
- `ms-loadgen` 改为真实购物流量，保留低频 `/work` 回归；
- `OrderBusinessDown` 业务探针接入恢复判定；
- 应用层故障：支付超时、支付拒绝、下单 500、库存冲突、购物车延迟；
- 压测器每轮清空购物车，避免单次结算买空库存。

## v0.3.11（2026-11-27）

- 助手短回答契约；巡检日报「通俗说明」；
- 工单详情总结与处置来源展示；
- 聊天页隐藏工具调用行，审计页保留。

## 2026-11-24：P1 只读能力收口

- 容量预测接入巡检日报；
- 新增服务 SLO / 异常检测 API；
- 新增工单草稿 API；
- 新增 Docker 日志只读摘要 API；
- 备份任务监控标记 blocked，不伪造数据；
- 新增 P1 定向测试；本地非 MCP 套件 294 passed。

## 2026-11-23：P0/P1 实验能力

- P0 独立巡检：Prometheus / HTTP / Docker 检查、覆盖率、异常与观测缺失三态；
- `/inspection` 日报页面；`/api/inspection/*` API；
- 同一窗口只保留一份当前日报，执行尝试单独留痕；
- P1 磁盘容量预测：`/api/capacity/disks`，复用 node_exporter 6 小时趋势预测未来 7 天；
- 新增 7 项 P0/P1 单测；
- 说明：P0 连续 7 天观察已跳过，未记为通过；当前是实验环境结果，不是生产容量承诺。

## v0.2.2（2026-11-11）

- 企业微信智能机器人：告警自动推送到单聊，回复「处理 / 诊断 / 多岗协同」即可启动三岗任务；
- 任务完成后自动把根因、处置方案和工单状态回传单聊；
- 三岗任务增加 `source=wecom` 标记和 `GET /api/team/jobs` 查询入口；
- 修复 ReAct 无进展终止时工具消息序列不完整、导致兜底总结失败的问题。

## 2026-11-04 今日进展

- 诊断证据五标签 + finding 引用校验上线
- 高置信度误报自动关单上线，真实巡检工单 50.2s 自动关单
- 症状探针替代告警状态轮询，首轮卡住的 3 张工单全部关单
- 修复 OOM 规则 `> 0` 被解析成 `< 0` 的边界 bug
- 补上 `AIOPS_SSH_HOST` 执行目标配置，平台首次自主执行 Docker 动作
- 监控栈配置入库，Token 改为模板渲染
- 第二轮 4 场景回归演练完成，测试增至 186 项

---

## 安全约定

- 工具层默认只读；写操作必须经过白名单与显式审批
- 执行层必须显式配置 `AIOPS_SSH_HOST`，没有默认主机
- 预算闸门在调用前拦截，不是事后算账
- `.env` 已在 `.gitignore`，任何情况下不提交密钥
- 服务默认只绑 `127.0.0.1`
