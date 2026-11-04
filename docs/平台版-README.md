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

### 三个页面

| 路径 | 用途 | 需要令牌 |
|---|---|---|
| `/` | **值班台**：CPU / 内存 / 磁盘 / 运行时长 + 抓取目标 + 告警，10 秒自动刷新 | 是 |
| `/console` | **智能运维控制台**：输入告警 → 三岗位工作栏（发现 / 诊断 / 处置）+ 诊断结论 | 是 |
| `/viewer` | **轨迹回放**：粘贴或上传一次运行的 JSON，逐步看决策链路 | 否 |

### 查看诊断轨迹

```bash
# 生成一份示例数据（真实 Prometheus + 真实内核循环）
.venv/Scripts/python.exe scripts/smoke_w4.py
# 然后浏览器打开 /viewer（运行时模板 app/static/viewer.html；离线单文件在 docs/experiments/viewer.html）
```

`/viewer` 支持三种数据来源：内置示例、上传 JSON 文件、粘贴 `POST /diagnose` 的返回。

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

## W7 运维知识库 RAG

```bash
.venv/Scripts/python.exe scripts/index_kb.py             # 建索引 + 三模式对比
.venv/Scripts/python.exe scripts/index_kb.py --rebuild   # 清空重建
```

- **语料**：`rag/corpus/` 6 篇运维 SOP（CPU / 内存 / 磁盘 / IO / 容器重启 / 采集异常），切成 **37 个 chunk**
- **向量检索**：DashScope `text-embedding-v3`，1024 维，带内容哈希缓存（重建索引不重复花钱）
- **关键词检索**：BM25，中文用字符 bigram 近似分词（不引 jieba，少一个依赖）
- **融合**：RRF（k=60），只看名次不看分数，免去调权重的玄学
- **工具**：`search_knowledge`（第 9 个工具），agent 按需检索，不查不花钱

三种模式的实测对比（5 个真实查询）：

| 查询 | vector 第一 | bm25 第一 | hybrid 第一 |
|---|---|---|---|
| CPU 打满怎么定位进程 | cpu-high ✅ | io-saturation ❌ | cpu-high ✅ |
| 容器退出码 137 | container-restart ✅ | container-restart ✅ | container-restart ✅ |
| du 和 df 对不上 | disk-full ✅ | disk-full ✅ | disk-full ✅ |
| /dev/shm 占用高 | memory-pressure ✅ | memory-pressure ✅ | memory-pressure ✅ |
| 图表断档 target down | metric-collect-failure ✅ | metric-collect-failure ✅ | metric-collect-failure ✅ |

**第一个查询正是混合检索存在的理由**：BM25 被 "CPU" 这个词带偏到 `io-saturation`（那篇的处置建议里也提到了 CPU），
而 RRF 融合后把 `cpu-high` 拉回第一。**单靠任一路都会出错，融合能纠偏。**



---

## W8 检索评测

```bash
.venv/Scripts/python.exe eval/retrieval_eval.py                              # 术语化 30 条
.venv/Scripts/python.exe eval/retrieval_eval.py --qa eval/qa_set_colloquial.json  # 口语化 10 条
```

两套 QA 集，故意用两种提问方式，结果完全颠倒：

| QA 集 | vector | bm25 | hybrid |
|---|---|---|---|
| 术语化（30 条，含 CPU / OOM / du 等词） | 97% / MRR 0.983 | **100% / 1.000** | 97% / 0.983 |
| **口语化（10 条，刻意不含术语）** | **80% / 0.833** | 50% / 0.533 | 70% / 0.750 |

### 三个结论

**① 问题措辞决定哪种检索占优。**
术语化时 BM25 满分（关键词精确匹配）；口语化时 BM25 掉到 50%，向量检索反超到 80%。
典型失败：「机器突然变得很卡，但看不出是哪里出了问题」——BM25 完全找不到 `cpu-high`，因为那篇文档里没有"卡"这个字。

**② 混合检索不是银弹。**
两轮里 hybrid 都不是最优。原因是 RRF 只加分不扣分：一路错的结果只要在另一路也排进前 20，就会被融合进候选，**在小语料上等于稀释了强信号**。

**③ 真实用户是口语化的 → 现阶段应以向量为主。**
值班群里没人说"请检查 node_load1 是否超过核数"，都说"机器好卡"。所以工具默认走 hybrid，但保留 `mode` 参数可切。

### 扩语料到 20 篇之后

语料从 6 篇扩到 **20 篇 / 123 chunk**（新增 GC、swap 抖动、inode 耗尽、日志暴涨、慢查询、连接池、MQ 堆积、5xx、网络延迟、丢包、DNS、镜像拉取、Pod Pending、证书过期），**主题故意交叉**（GC↔CPU、swap↔IO、inode↔磁盘满）。QA 集扩到 **66 条**。

| 模式 | Hit@1 | Hit@3 | MRR |
|---|---|---|---|
| vector | 86% | 94% | 0.896 |
| bm25 | 86% | 100% | 0.922 |
| hybrid | 86% | 98% | 0.917 |
| **hybrid + LLM rerank** | **91%** | 98% | **0.947** |

**三种检索全部卡在 86%——说明瓶颈不在检索策略，在排序精度。**

加 LLM 重排后 Hit@1 提到 **91%**、MRR **0.947**；语义类问题提升最明显：**87% → 95%**。
代价是 66 条 QA 多花 168 秒、约 $0.02。

> **为什么不用厂商 rerank API**：DashScope 的 `gte-rerank` 端点对本账号返回 403（未开通），兼容模式不支持 `/rerank`。
> 所以用现成 chat 模型做 LLM-as-reranker——一次几百 token，成本可控，且不引新依赖。
> 面试如果问 cross-encoder 和 LLM reranker 的取舍：前者快但需要部署模型，后者慢但零运维、能理解复杂语义。


---

## 评测结果（2026-11-01，5 个真实故障案例）

```bash
.venv/bin/python eval/harness.py              # 全部
.venv/bin/python eval/harness.py --only 001_cpu_hog
```

两轮完整评测（同一批案例，中间修了 tmpfs 注入与预算重置）：

| 案例 | 第一轮 | 第二轮 | 第二轮的结论 |
|---|---|---|---|
| 001 CPU 打满 | PASS | **PASS** | `stress-ng` PID 18635/18636 持续占用 98% CPU |
| 002 内存压力 | FAIL | **PASS** | page cache / tmpfs 占用过高（58.6%），MemAvailable 不足 |
| 003 磁盘空间 | PASS | **FAIL** | 「证据不足」——查到 53%，但认为未越界 |
| 004 采集目标不可达 | PASS | **PASS** | node-exporter 容器未运行，Prometheus 无法抓取 |
| 005 IO 饱和 | PASS | **PASS** | `stress-ng-hdd` 进程导致高 IO 等待 |

**命中率两轮都是 4/5 = 80%｜第二轮平均 6.0 步 / 21.9s / $0.0086｜总计 $0.043**

四个关键发现：

1. **工具决定诊断精度**。加 `list_processes` 之前，001 的结论是"Prometheus 服务自身 CPU 100%"（错），
   加了之后变成"stress-ng PID 18635 占用 98%"，**步数从 8 降到 4、耗时从 45s 降到 11s**。
   没有进程级工具，agent 只能在服务层面猜。
2. **003 两轮反差暴露了稳定性问题**：第一轮判 PASS（识别出磁盘掉了 12.85GB），第二轮判 FAIL（"证据不足"）。
   同一案例、同一模型，结果不同——**这正是"单次通过率 ≠ 可靠性"的证据，评测必须跑多次报方差**。
3. **003 的失败还有案例设计原因**：注入 12G 后磁盘只到 53%，确实不构成"异常"；
   而且 agent 缺少"磁盘占用明细"工具（df/du），看到 53% 也无法定位到是谁写的。
   **案例强度不够 + 工具缺失，两个问题叠加。**
4. **发现并修复一个只在连续运行时暴露的 bug**：`CostLedger` 是进程级单例，
   `_run_usd` 从不重置，跑完 5 个案例累计到 $0.045 后，第 6 次运行直接误判"超预算"并拒绝所有请求。
   修法：每次 `ReactAgent.run()` 开头 `reset_budget()`。

---

### 严格判分 vs 宽松判分（同一批案例，同一轮运行）

加上 `require_any`（必须指名到具体进程/容器/文件）之后：

| 口径 | 结果 | 含义 |
|---|---|---|
| 宽松（只看方向） | **5/5 = 100%** | 说对了"是 CPU / 内存 / 磁盘 问题" |
| **严格（必须指名对象）** | **3/5 = 60%** | 说对了"是 stress-ng / node-exporter / tmpfs" |

| 案例 | 宽松 | 严格 | 差在哪 |
|---|---|---|---|
| 001 CPU 打满 | ✅ | ✅ | 指名 `stress-ng` |
| 002 内存压力 | ✅ | ⚠️ PART | 只说"内存"，没指出 tmpfs / shm |
| 003 磁盘空间 | ✅ | ⚠️ PART | 只说"磁盘"，归因给 Prometheus 写入（错） |
| 004 采集不可达 | ✅ | ✅ | 指名 `node-exporter` |
| 005 IO 饱和 | ✅ | ✅ | 指名 `stress-ng-hdd` |

**这组数字给出了"工具决定能力边界"的定量证据**：

- 有 `list_processes` 的案例（001 / 005）→ **能指名到进程**
- 缺磁盘明细工具（`df` / `du`）的案例（003）→ **只能说到"磁盘"就停了**
- 缺内存明细工具（`smem` / `/proc/meminfo` 细分）的案例（002）→ 同样停在"内存"层面

**方向正确率 100%，归因准确率 60%。** 这两个数之间的差距，就是工具缺口的大小。

### 补上两个工具之后

新增 `check_disk_usage`（`df` + `du -xhd1` + 常见热点目录）和 `memory_detail`（解析 `/proc/meminfo` 的 AnonPages / Cached / Shmem / Slab + `/dev/shm`）：

| 案例 | 补工具前 | 补工具后 | 新结论 |
|---|---|---|---|
| 002 内存压力 | ⚠️ PART | **PASS** | "/dev/shm 中存在大量未释放的 POSIX 共享内存段，占用 750MB 且不可自动回收" |
| 003 磁盘空间 | ⚠️ PART | **PASS** | "/tmp 目录异常占用 13G，疑似被删除但仍被进程打开的大文件" |

**严格命中率从 60% 回到 100%，全部来自工具，prompt 一行没改。**

这组对照是整份文档里最有说服力的一处：
**agent 的归因能力上限，由它手上的工具决定，而不是由提示词决定。**

> 注：003 的"被删除但仍被打开"是个过度推断——文件其实还在（`fallocate` 创建的普通文件）。
> 它的推理路径是对的（`lsof +L1` 的知识用对了），但用错了场景。这说明严格判分仍需要人工复核。


---

## 稳定性测试（001_cpu_hog × 6 次）

```bash
.venv/bin/python eval/stability.py --case 001_cpu_hog --repeats 6
```

| 指标 | 值 |
|---|---|
| 关键词判分通过率 | **6/6 = 100%**，方差 0，标准误 0 |
| **人工复核准确率** | **5/6 = 83%** |
| 步数 | 均值 4.67（4–8） |
| 耗时 | 均值 16.55s（14.9–19.5s） |
| 单次成本 | 约 $0.005–0.010 |

**第 6 次虽然判 PASS，但把根因归到 node-exporter 容器上（实际是 stress-ng），属于"命中关键词但归因错误"。**

这条是本次评测最重要的结论：**关键词判分不可信，自动化通过率会高估真实准确率约 17 个百分点。**
要么人工复核，要么上 LLM-as-judge，要么把判分标准细化为"必须指名到具体进程或组件"。

---

## 验证现状（2026-11-01）

- 单元测试：**73 passed**
- 真实数据集成：工具层连真实 Prometheus（`47.99.2.222:9090`），查目标 / CPU / 内存 / 磁盘全部返回成功
- **端到端真实模型（qwen-plus）**：7 次调用 / 7 步取证 / 11.6 s / **$0.0085**
  结论：CPU 1.51%、内存 41.33%、磁盘 21.10%、iowait 0.011%，均正常；置信度 0.95
- MCP 链路：外部客户端通过 stdio 协议列出 5 个工具并真实调用成功
- **故障演练（2026-11-01，真实注入）**：CPU 压测 90 秒，同一故障在两种采样窗口下表现完全不同：

  | 采样窗口 | 压测进行中 | 页面判定 |
  |---|---|---|
  | `rate(...[2m])` | CPU 28.67% | `ok`（故障被平滑掉） |
  | `rate(...[1m])` | CPU **100%** | `critical`（立刻可见） |

  结论：**面板用 1 分钟窗口（要灵敏），告警规则用 2 分钟窗口（要稳，避免抖动误报）**。用途不同，窗口长度不该一致。

- **发现并修复的真实缺陷**：模型把 `100-(idle*100)` 算出的 `1.46` 误读成「idle 只有 1.46% → CPU 98.5%」。
  修法：工具返回时带上原始 PromQL + prompt 强制「表达式 → 数值 → 结论」的证据格式。

- **发现并修复的第二个缺陷**：步数用尽时返回空结论。修法：追加一次不带工具的强制总结（`FORCE_CONCLUDE`），
  证据不足则明确写「证据不足」并给低置信度，而不是返回空白。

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
