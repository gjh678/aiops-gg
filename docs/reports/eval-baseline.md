# 评测基线（本地 harness）

- 生成时间：2026-11-01T20:33:11.228491+08:00
- 数据源：`evidence/cases.json`
- 有效运行数：**N=1**（eligible，含加载失败）
- 成功加载 / 加载失败：1 / 0

> **限制**：N=1，不能支撑统计显著性。根因准确率只报 Avg@1，trace 只记录单一结论，不伪造 top-k。

## 样本

| case | trace | 状态 | 说明 |
| --- | --- | --- | --- |
| `carts-db-20260930-233014` | `evidence/runs/20260930-233014-291020.json` | 有效 | root_cause=carts-db · stop=finish |
| `legacy-pre-trace-fix` | `evidence/runs/20260930-232848-3e34a1.json` | 已排除 | trace 修复前生成：outcome.steps=4 但 steps 仅 3 条，step 缺 action/obs_digest/raw_ref，指标不可信 |

## 指标

| 指标 | 值 | 分母/样本 |
| --- | --- | --- |
| 成功率 | 1.0 | eligible N=1，加载失败计失败 |
| 根因准确率 Avg@1 | 1.0 | 有标准答案的 eligible 案例 1 条，加载失败判错 |
| 平均步数 | 10.0 | 成功加载 1 条 |
| 平均耗时（s） | 10.95 | 成功加载 1 条 |
| 平均 tokens | 26211.0 | 成功加载 1 条 |
| 平均费用（元） | 0.027694 | 成功加载 1 条 |
| 工具调用数 / 失败数 | 9 / 0 | 成功加载 1 条 |
| 工具调用失败率 | 0.0 | 成功加载 1 条 |
| 护栏拦截次数 | 0 | guardrails 非空时以汇总为准，否则回退 blocked steps，不双计 |
| stop_reason 分布 | {"finish": 1} | 成功加载 1 条 |

## 排除与限制

- N(eligible)=1，样本量不足以支撑统计显著性。
- 成功率与 Avg@1 的分母为 eligible（含加载失败）；均值仅基于成功加载的 1 条 trace。
- 根因指标只报 Avg@1；trace 只记录单一结论，不伪造 top-k。
- legacy-pre-trace-fix 的 trace 已排除，不进入任何统计。
- 已排除 `legacy-pre-trace-fix`：trace 修复前生成：outcome.steps=4 但 steps 仅 3 条，step 缺 action/obs_digest/raw_ref，指标不可信
