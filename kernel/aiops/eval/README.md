# kernel/aiops/eval

评测 harness。**当前为目录骨架，无实现代码。**

## 计划职责

- 批量运行同一场景 N 次，产出可比较的指标
- 读取 `evidence/runs/` 的 trace 计算：准确率、平均步数、单次成本、稳定性方差
- 支持组织形态对照（单 Agent / 三岗 / 五岗）

## 指标口径（先定口径，后写实现）

| 指标 | 数据来源 | 备注 |
|---|---|---|
| 根因准确率 | `outcome.root_cause` vs 场景标准答案 | 需先有 `scenario/` 标准答案 |
| 平均步数 | `outcome.steps` | 仅使用记录完整的 trace |
| 单次成本 | `outcome.cost_yuan` | 价格表版本需一并记录 |
| 工具调用准确率 | `steps[].action` + `ok` | `raw_ref` 为空的 trace 不可用 |
| 稳定性方差 | 同场景 N 次重复 | N 次须同模型同提示词 |

## 边界

- 标记为 `legacy-pre-trace-fix` 的 trace 不得进入统计。
- 评测结论不得跨环境混算（在线实机与离线回放须分开报告）。
