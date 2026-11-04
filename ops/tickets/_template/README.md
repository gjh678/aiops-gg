# 工单模板

| 文件 | 岗位模型 | 用途 |
|---|---|---|
| `ticket.three-role.json` | **三岗**（诊断岗 / 处置岗 / 复盘调度岗） | 新建工单使用此模板 |
| `ticket.json` | 旧版多岗（值班调度 / 日志分析 / 根因分析 / 处置执行 / 复盘归档） | 本地留档，不提交 Git；仅用于对照历史工单 `T20260927-001` |

## 三岗模板相对旧版多岗的扩展

- `handoffs[]`：岗位间交接记录（谁交给谁、何时、要求什么、产物在哪）
- `diagnosis`：诊断岗的结构化结论（`findings[]` + `evidence_refs[]` + 置信度）
- `evidence[]`：改为结构化对象，含 `tool` / `command` / `raw_ref` / `sha256`
- `action_plan.approval` / `.execution.verification`：审批与执行验证的结构化留痕
- `model` / `prompt` / `usage` / `stop_reason`：模型、提示词版本与成本可复算

## 版本

`schema_version` 当前为 `3.0`。字段变更须同步 `kernel/aiops/trace.py` 的对应字段，
并更新本说明。

## 历史工单

`T20260927-001` 是旧版多岗时期的真实工单，**保持原样不做改写**，
作为该形态的历史黄金案例。
