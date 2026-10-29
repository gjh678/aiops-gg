# 验收报告 v1 · 离线 MVP

- 日期：2026-10-29
- 代码基线：`7c15e93 feat(eval): add offline evaluation harness`（本次文档提交之前）
- 最近标签：`checkpoint-cleanup-2026-10-29`
- 工作区：本次提交前仅有 README、本文档、`docs/07` 与重生成的
  `docs/reports/eval-baseline.{md,json}` 改动；无未跟踪文件
- 最终结论：**离线答辩 MVP GO；真实环境实验 NO-GO / 待环境**

## 1. 验收范围

| 阶段 | 内容 | 状态 |
|---|---|---|
| P0 | 三岗契约、岗位 trace、handoff 顺序 | 已完成 |
| P1 | 编排状态机、审批闸门、工单落盘、HTML 复盘页 | 已完成 |
| P2 | 三岗离线 fixture 演示与端到端测试 | 已完成 |
| P2.5 | 演示产物、HTML 转义、路径与 CLI 稳定性 | 已完成 |
| P3-local | `KernelRoleRunner`：岗位提示词、JSON 契约、工具白名单 | 已完成 |
| RAG MVP | 本地切块 + BM25 + hashing 向量 + RRF + rerank + `search_knowledge`/MCP | 已完成 |
| 评测 harness | trace + case manifest 离线统计，报告输出 | 已完成（仅 N=1 链路验证） |

## 2. 测试与复核

| 项目 | 结果 |
|---|---|
| 完整测试 `kernel/tests/run_tests.py` | **256/256 passed** |
| `compileall` | 通过 |
| Markdown 相对链接 | 无失效链接 |
| `git diff --check` | 通过 |

## 3. 可执行命令

从仓库根目录运行：

```bash
# 三岗离线演示：默认停在 awaiting_approval
python kernel/team_demo.py

# 模拟人工审批 + 验证，追加 closure
python kernel/team_demo.py --approve

# 本地知识库检索（不接 LLM/网络）
python kernel/rag_demo.py --query "上次 carts-db 怎么处理" --top-k 3

# 离线评测基线（生成 docs/reports/eval-baseline.md 与 JSON）
python kernel/eval_demo.py

# 完整测试
python kernel/tests/run_tests.py
```

三个 demo 均可在任意 cwd 用绝对路径运行；演示数据来自离线 fixture，
`team_demo` 不会执行任何真实处置命令。

## 4. 当前基线限制

- `evidence/cases.json` 有效运行 **N=1**：成功率 1.0、根因 Avg@1 1.0，
  只能说明评测链路连通，**不能支撑统计显著性**。
- `legacy-pre-trace-fix` 的 trace 字段不完整，已在 manifest 中排除。
- 所有诊断结论来自离线 fixture 或本地知识库，不代表真实线上环境。
- hashing embedder 仅用于离线测试，不是生产语义模型。

## 5. 仍未完成

- 服务器相关 P3：真实 Prometheus / Docker / 日志只读工具接入。
- 服务器相关 P4：真实 SSH、监控链路与可复现故障注入环境。
- RAG 生产向量后端、召回引用接入诊断岗与技能沉淀。
- 评测 harness 的正式批量实验（每场景 N≥10、方差）与 RCAEval 回测。
- 影子模式与真实人工对照记录。
- 历史凭据清理。
- 统一观测 API、Loki/Alloy 日志链路、可部署在线前端。

## 6. 结论

离线答辩 MVP 达到可演示、可复算、可追溯的要求，**允许按离线范围 GO**。
真实服务器诊断、P4 环境重建与批量评测尚不具备条件，相关结论一律
**NO-GO / 待环境**，不得用离线 fixture 结果替代真实实验。
