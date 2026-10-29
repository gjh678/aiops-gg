# kernel/aiops/eval

离线评测 harness：只读 `evidence/runs/` 的 trace 与 `evidence/cases.json`，
不连服务器、不调 LLM。实现在 `harness.py`，入口为 `kernel/eval_demo.py`。

## 用法

```bash
# 仓库根目录执行；也可在任意 cwd 用绝对路径调用
python kernel/eval_demo.py
# 默认输出：
#   docs/reports/eval-baseline.md
#   docs/reports/eval-baseline.json
```

可覆盖参数：`--manifest`、`--out-md`、`--out-json`。

## case manifest

`evidence/cases.json` 每条 case：

| 字段 | 说明 |
|---|---|
| `id` | 唯一标识 |
| `trace` | trace 路径，相对路径按 manifest 所在仓库根解析 |
| `expected_root_cause` | 标准根因，用于 Avg@1；缺省则该条不参与准确率分母 |
| `excluded` / `exclude_reason` | 排除标记与原因，排除样本不加载、不统计 |

## 指标口径

**分母口径**：`eligible = manifest 中 excluded != true 的全部案例`。加载失败不是
“没跑过”，不能从分母删除：trace 缺失或 JSON 损坏时 `success=false`，若该案例有
`expected_root_cause` 也按判错进入 Avg@1 分母。均值类指标只对成功加载的 trace
计算，并在报告中标注样本数。

| 指标 | 口径 |
|---|---|
| `eligible_runs`（报告中的 N） | 未排除案例数，含加载失败 |
| `valid_loaded_runs` / `failed_loaded_runs` | 成功加载 / 加载失败的 eligible 案例数 |
| 成功率 | 成功加载且 `stop_reason == "finish"`、根因与标准答案一致的案例数 ÷ `eligible_runs` |
| 根因准确率 | **Avg@1**：正确根因数 ÷ 有标准答案的 eligible 案例数；加载失败判错 |
| 平均步数/耗时/tokens/费用 | 仅对成功加载的 trace 求均值，报告标注样本数 |
| 工具调用失败率 | `steps[].action` 非空且非 `finish` 的步计为调用，`ok == false` 计为失败 |
| 护栏拦截 | `guardrails` 非空时取其数值总和；为空时回退统计 `steps[].blocked`；**不双计** |
| stop_reason 分布 | 仅统计成功加载的 trace |

加载失败明细保留在 `failed_runs`，但不从总量删除；缺 manifest 或
manifest/trace 非法 JSON 直接抛错，不静默跳过。

## 边界

- 标记为 `legacy-pre-trace-fix` 的 trace 不得进入统计，已在 manifest 中 `excluded`。
- 当前只有 **N=1**，报告明确写出“不能支撑统计显著性”，不得据此下结论。
- 评测结论不得跨环境混算（在线实机与离线回放须分开报告）。
- 本 harness 只做离线回放统计；批量真实运行、方差与组织形态对照尚未实现。
