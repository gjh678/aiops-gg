# AIOps Agent Platform

> 一个能自主诊断微服务故障、并且能证明自己诊断得对的运维智能体平台。

自研 ReAct 内核 + 可插拔工具层 + 成本账本，目标是回答三个问题：
**它怎么想的？它说的对不对？它花了多少钱？**

---

## 当前进度

| 阶段 | 内容 | 状态 |
|---|---|---|
| W1 | 项目骨架：FastAPI 分层 / 配置 / 结构化日志 / Dockerfile | ✅ |
| W2 | LLM 适配层：OpenAI 兼容协议 / 多 provider / 重试退避 / 成本记账 / 预算闸门 | ✅ |
| W3 | 工具层 v1：查指标 / 查目标 / 查告警 / 列容器 / 取日志 | ✅ |
| W4 | ReAct 内核：四重终止条件 / 重复动作检测 / 观测压缩 / 可回放 Step | ✅ |
| W5 | 上下文工程：truncate / summary / reference 三策略、原始观测落盘、按需回读 | ✅ |
| W6 | 工具层 MCP 化：独立进程、标准协议、可被任意 MCP 宿主复用 | ✅ |
| W7–W8 | 运维知识库 RAG + 检索评测 | 待做 |
| W9 | 离线回放 harness（RCAEval 批跑） | 待做 |
| W10 | Tracing 与轨迹可视化 | 待做 |
| W11 | 记忆分层与技能沉淀 | 待做 |
| W12 | 消融实验（护栏 / 单多 agent / 模型档位） | 待做 |

---

## 快速开始

```bash
# 1. 建环境
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt   # Windows
# source .venv/bin/activate && pip install -r requirements.txt  # Linux/macOS

# 2. 配置
cp .env.example .env
# 编辑 .env，填入 LLM_API_KEY（DeepSeek / 通义 / Moonshot 任一）

# 3. 起服务
.venv/Scripts/python.exe -m uvicorn app.main:app --reload --port 8000

# 4. 验证
curl http://127.0.0.1:8000/health
curl http://127.0.0.1:8000/tools
```

诊断一次：

```bash
curl -X POST http://127.0.0.1:8000/diagnose \
  -H "Content-Type: application/json" \
  -d '{"query":"监控告警：主机 CPU 持续 90% 以上","max_steps":8}'
```

### 打开值班台

```bash
.venv/Scripts/python.exe -m uvicorn app.main:app --port 8000
# 浏览器打开 http://127.0.0.1:8000/
```

首页由后端直接托管，不依赖任何前端构建工具。展示四项指标（CPU / 内存 / 磁盘 / 运行时长）、
抓取目标健康、firing 告警，每 10 秒自动刷新。

数据来自 `GET /api/overview` —— 后端自己查 PromQL 聚合，**不嵌 Grafana**，所以 Grafana 挂了页面也不会白屏。

### 查看诊断轨迹

```bash
# 生成一份示例数据（真实 Prometheus + 真实内核循环）
.venv/Scripts/python.exe scripts/smoke_w4.py
# 然后用浏览器打开 viewer.html，零依赖单文件
```

`viewer.html` 支持三种数据来源：内置示例、上传 JSON 文件、粘贴 `POST /diagnose` 的返回。

它展示的是**决策轨迹**而不是聊天记录：每一步的 thought / action / 参数 / 观测 / token / 成本都能展开查看。
这份东西在答辩和面试里的价值，远高于一个聊天界面。

---

## 目录结构

```
app/            HTTP 层：FastAPI 入口、路由、配置、日志
agent/          ReAct 内核：core.py（循环）、types.py（可回放结构）、prompts.py
llm/            模型适配：base.py（协议）、openai_compat.py（客户端）、cost.py（账本）、registry.py（工厂）
tools/          工具层：prometheus.py、docker_tools.py、registry.py
eval/           评测 harness（W9）
guardrails/     风险闸门（W12）
mcp_servers/    MCP 封装（W6）
scripts/        冒烟与验证脚本
tests/          单元测试（49 个）
```

---

## 设计取舍（面试会被问的三条）

**1. 不用 LangChain 的 AgentExecutor 当主循环。**
黑盒，出问题查不进去，也学不到东西。内核自己写，才有资格谈终止条件、上下文策略、成本控制。

**2. 多智能体不是起点。**
先将单 agent + 工具 + 评测跑通；多 agent 是 W12 的实验变量，要用消融实验证明它到底在什么条件下有收益。

**3. 观测只放摘要，原始数据落盘。**
工具返回先压缩再进上下文，上下文占用从 O(数据量) 降到 O(结论数)。W5 会把这个策略做成可切换的。

---

## 验证现状（2026-11-01）

- 单元测试：**61 passed**
- 真实数据集成：工具层连真实 Prometheus（`47.99.2.222:9090`），查目标 / CPU / 内存 / 磁盘全部返回成功
- **端到端真实模型（qwen-plus）**：7 次调用 / 7 步取证 / 11.6 s / **$0.0085**
  结论：CPU 1.51%、内存 41.33%、磁盘 21.10%、iowait 0.011%，均正常；置信度 0.95
- MCP 链路：外部客户端通过 stdio 协议列出 5 个工具并真实调用成功
- **发现并修复的真实缺陷**：模型把 `100-(idle*100)` 算出的 `1.46` 误读成「idle 只有 1.46% → CPU 98.5%」。
  修法：工具返回时带上原始 PromQL + prompt 强制「表达式 → 数值 → 结论」的证据格式。

复现命令：

```bash
.venv/Scripts/python.exe scripts/diagnose.py     # 真实模型诊断（消耗 token）
.venv/Scripts/python.exe scripts/smoke_w3.py     # 真实工具
.venv/Scripts/python.exe scripts/smoke_w4.py     # 真实工具 + 内核循环（脚本化模型）
.venv/Scripts/python.exe scripts/smoke_mcp.py    # MCP 协议链路
```

> 前置：本机已建立 SSH 隧道 `-L 9090:127.0.0.1:9090`，因为服务器上的 Prometheus 只绑回环。

---

## 安全约定

- 工具层**只读**：不提供重启、删除、限流等写操作；建议动作只写进 `suggested_action` 交人工审批
- 预算闸门在**调用前**拦截，不是事后算账
- `.env` 已在 `.gitignore`，任何情况下不提交密钥
- 服务只绑 `127.0.0.1`，通过 SSH 隧道访问
