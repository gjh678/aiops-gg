# legacy

历史实现归档。**不属于当前主线，不参与新实验。**

当前主线：

- `kernel/` —— 自研 ReAct 内核（单 Agent 可用，三岗编排待做）
- `ops/tickets/` —— 工单与证据链
- `evidence/` —— 已完成真实运行的 trace 与清单

| 目录 | 内容 | 说明 |
|---|---|---|
| `runtimes/` | `aiops_agent.py`（单 Agent）、`aiops_multiagent.py`（五岗 LangGraph） | 见 `runtimes/README.md` 的已知阻断 |
| `templates/` | `five-role-ticket.json` | 五岗时期的工单模板快照 |

## 为什么归档而不是删除

这两份实现是论文中"单 Agent → 五岗 → 三岗"演进过程的实现存证，
并且 `aiops_multiagent.py` 是 2026-09-27 真实工单 `T20260927-001` 的生成者。
删除会切断该工单与代码之间的对应关系。

## 边界

- 归档不等于可用：两个脚本依赖的云主机已到期，`urllib.error` 缺陷未修。
- 归档不等于认可：五岗形态已被三岗取代，相关结论以 `docs/02-系统架构设计.md` 为准。
