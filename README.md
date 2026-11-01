# AIOps 微服务故障诊断与处置系统

> **2026-11-01 融合说明**：本仓库已并入 11-01 交付包（平台版：FastAPI 服务 + 9 个工具 + 真 RAG + 部署）。
> 平台代码在根目录 `app/ agent/ llm/ tools/ rag/`，原 `kernel/` 三岗实现保留为历史与消融基线。
> 详见 [融合说明](docs/融合说明.md)；平台版原始文档见 [平台版 README](docs/平台版-README.md)。

本仓库用于毕业设计《基于多智能体协同的微服务故障诊断与处置系统设计与实现》。项目目标不是做一个只会回答问题的运维聊天框，而是形成一条可复现的闭环：

```text
故障注入 → 多源观测 → 三岗协同诊断 → 处置审批
        → SLO 验证 → 复盘归档 → 评测与知识沉淀
```

## 当前状态

| 模块 | 状态 |
|---|---|
| 自研 ReAct 内核 | 已实现最小可用版本 |
| 工具风险闸门、并发、重试、MCP | 已实现并通过测试 |
| 单 Agent 真实诊断 | 已对同一个 `carts-db` 案例跑通两次 |
| 三岗协同（P0/P1/P2/P2.5） | 契约、编排、离线 fixture 演示、单文件 HTML 复盘页均已完成 |
| Kernel 岗位执行（P3-local） | 三岗可改由自研 ReAct 内核执行，含岗位提示词与工具白名单；真实服务器工具仍未接入 |
| 本地 RAG（MVP） | **已完成**：Markdown 切块 + BM25 + hashing 向量 + RRF + rerank，带引用；只读工具 `search_knowledge` 已接入 MCP，不接 LLM/网络；生产向量后端未接入 |
| 离线评测 harness | **已完成**：读取 trace 与 case manifest，输出成功率、Avg@1、步数/成本、工具失败率、护栏与 stop_reason；正式批量实验、N≥10 方差与 RCAEval 回测未完成 |
| 影子模式 | 尚未完成 |
| Alloy/Loki、cAdvisor、Alertmanager | 尚未完成 |

> 当前三岗演示使用 `kernel/fixtures/carts-db-500/` 的**离线 fixture**，
> 不代表真实线上诊断；`KernelRoleRunner` 已能在 FakeLLM 下驱动三岗，
> 但真实 Prometheus/Docker/日志/SSH 工具接入仍属 P3 剩余部分与 P4。

当前最权威的项目文字基线见 [文档导航](docs/README.md)。
最近一次阶段验收见 [验收报告 v0](docs/reports/验收报告-v0.md)。

## 三岗协同（2026-11-01）

单 Agent 走 `/diagnose`，三岗走 `/api/team/run`，两条路径共用同一个 `agent.core.ReactAgent`，
只是每岗一套提示词 + 一套工具白名单。

| 岗位 | 工具 | 产出 |
|---|---|---|
| 复盘调度岗（派单） | 无 | 优先级 / 受影响服务 / 排查方向 |
| 诊断岗 | 9 个只读工具 | 根因 / findings / evidence / unverified |
| 处置岗 | 无 | 分级步骤 / 审批项 / 回滚方案 |
| 复盘调度岗（复盘） | 无 | 复盘报告 / 知识候选 |

流程：派单 → 诊断 → 处置 → **人工审批** → 复盘关单。工单落盘在 `tickets/<case_id>/`
（`01-dispatch.md` ~ `05-report.md` + 可还原的 `case.json`）。

```bash
# 跑一次三岗（停在待审批，不自动执行）
curl -X POST http://127.0.0.1:8000/api/team/run \
  -H "X-Access-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"query":"主机 CPU 持续 90% 以上"}'

# 人工审批 + 验证，然后复盘关单
curl -X POST http://127.0.0.1:8000/api/team/<case_id>/approve \
  -H "X-Access-Token: $TOKEN" -H "Content-Type: application/json" \
  -d '{"approved_by":"值班长","verification":{"result":"P99 回到 130ms"}}'
```

页面：`/team`（三岗）、`/console`（单岗，作为对照基线）。

## 快速验证

在本机项目根目录运行：

```powershell
.\.venv\Scripts\python.exe kernel\tests\run_tests.py
.\.venv\Scripts\python.exe kernel\demo.py --check
```

离线三岗演示不需要任何服务器、模型或网络，可从**任意 cwd** 用绝对路径运行：

```bash
# <仓库根> 换成实际路径；默认停在 awaiting_approval 并写出工单
python <仓库根>/kernel/team_demo.py

# 模拟人工审批 + 验证，随后 closure，并生成 index.html
python <仓库根>/kernel/team_demo.py --approve
```

产物写入 `<仓库根>/ops/tickets/local-demo-<timestamp>/`，包含
`index.html`、`ticket.json`、`team_trace.json`、`01-05` Markdown。
所有输出都会标注“离线 fixture 演示，不是真实线上诊断”。

本地知识库检索同样离线，可从任意 cwd 运行：

```bash
python <仓库根>/kernel/rag_demo.py --query "上次 carts-db 怎么处理" --top-k 3
```

检索使用 BM25 + hashing 向量 + RRF 的**本地混合检索 MVP**；其中 hashing
embedder 仅用于离线测试，不是语义模型，生产向量后端待接入。

真实诊断还需要设置 `DEEPSEEK_API_KEY`，并建立到被观测系统的 SSH/监控链路。

## 文件夹说明

| 路径 | 用途 | 是否属于最终交付 |
|---|---|---|
| `team/` | 三岗协同（调度/诊断/处置）+ 人工审批闸门，接平台版 ReAct 内核 | 是，当前主线 |
| `app/` `agent/` `llm/` `rag/` `tools/` | 平台版：FastAPI 服务、ReAct 内核、模型适配、RAG、9 个只读工具 | 是，当前主线 |
| `kernel/` | 自研 ReAct 内核、工具层、trace、MCP Server、测试 | 历史实现与消融基线 |
| `ops/` | 工单、证据链、人工审批记录和运维知识案例 | 是 |
| `docs/` | 需求、架构、实验、验收、环境和场景库 | 是 |
| `evidence/` | 已完成真实运行的决策轨迹、证据清单与 sha256 校验值 | 是，答辩举证材料 |
| `_unused/` | 旧五岗 Agent、重复 trace、旧演示产物和生成缓存 | 否，可安全清理 |
| `legacy/` | 单 Agent 与 LangGraph 五岗旧版运行时、五岗模板快照 | 历史基线，仅作对照，不参与新实验 |
| `scenario/` | 故障场景库骨架，当前只有 README，无实现代码 | 是（骨架），后续填充 |
| `deploy/` | 部署与环境骨架，当前只有 README，无实现代码 | 是（骨架），后续填充 |
| `legacy/runtimes/aiops_agent.py` | 单 Agent 早期基线，用于组织形态对照 | 历史基线，不参与新实验 |
| `legacy/runtimes/aiops_multiagent.py` | LangGraph 五岗旧版，用于历史对照 | 历史基线，非最终三岗架构 |
| `.claude/` | Claude Code 本地配置与 Bash 护栏；旧五岗 Agent 已移入 `_unused/` | 否，本机工具配置 |
| `.venv/` | 本机 Python 虚拟环境 | 否，可随时重建 |
| `.workbuddy/` | 本机协作工具元数据 | 否 |

## 基本原则

1. 被观测系统与智能体分离，故障注入不能影响诊断进程。
2. Agent 只持有预注册工具，写操作必须人工审批，破坏性动作默认禁止。
3. 原始遥测落盘，模型上下文只读结构化摘要和证据引用。
4. 每个结论必须能追溯到工具观测、trace 和标准答案。
5. 没有测试或实验证据的能力，只能写“计划”或“部分完成”，不能写成“已实现”。

## 尚未完成

- 服务器相关：真实 Prometheus / Docker / 日志只读工具接入（P3）
- 服务器相关：真实 SSH / 监控链路与故障注入环境（P4）
- 统一观测 API 与 Loki/Alloy 日志链路
- 自动故障场景库与批量回放
- RAG 生产向量后端、把召回引用接入诊断岗、技能沉淀
- 评测 harness 的正式批量实验（每场景 N≥10、方差）与 RCAEval 回放/三组对照
- 影子模式与真实人工对照记录
- 可部署版本、持续巡检与在线前端服务（当前只有本地单文件 HTML）
