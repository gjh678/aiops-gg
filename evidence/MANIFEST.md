# 实验证据清单

本目录保存**已完成的真实运行**的决策轨迹（trace），用于论文复算与答辩举证。
原始取证正文（容器日志等）不在此处入库。`evidence/private-raw/` 为预留目录（已被 Git 忽略），本轮未复制任何原始正文。

## runs/

| 文件 | 运行时间 | 模型 | 根因结论 | 置信度 | 成本 | 状态 | sha256 |
|---|---|---|---|---|---|---|---|
| `20260930-232848-3e34a1.json` | 2026-09-30 23:28:48 | deepseek-chat | carts-db | — | — | **legacy-pre-trace-fix** | `b3ee50f7887e3d29f5b16794d63e0b440acc12b6dd33681c00950c75204652d1` |
| `20260930-233014-291020.json` | 2026-09-30 23:30:14 | deepseek-chat | carts-db | 0.85 | 0.027694 元 | 有效 | `63e1c0f93ecb052c0e59ba644a60b99dbdf9d8b1683e414981adade1b488dd88` |

### 关于第一份（legacy-pre-trace-fix）

**该 trace 不得用于任何指标统计。** 它是 trace 记录逻辑修复前的产物，存在记录不一致：

```
outcome.steps = 4      实际 steps 数组长度 = 3
step 1/2/3 的 action 字段为空
step 1/2/3 的 obs_digest 字段为空
raw_ref 非空的 step 数 = 0
```

即「工具使用」维度所需的数据源在该份 trace 中完全缺失。它只能作为"修复前状态"的存证，
用于说明缺陷的存在，不能用于计算调用准确率、无效调用率或参数错误率。

### 关于第二份

记录完整：`outcome.steps = 10` 与 `len(steps) = 10` 一致，10 条 step 均有 action、
有 obs_digest，其中 9 条带 raw_ref。可作为单 Agent 基线样本。

## 未入库内容

`evidence/private-raw/` 是**预留目录，当前为空**。本轮整理未复制 `kernel/data/raw/` 中的
原始取证正文（含容器日志原文）。该目录已被 `.gitignore` 排除；后续如需归档，应先脱敏再入库。

## 复算方式

复算分两件互不替代的事：**跑测试证明内核行为**，**核哈希证明 trace 未被改动**。

### 一、内核行为验证（`run_tests.py`）

```powershell
.\.venv\Scripts\python.exe kernel\tests\run_tests.py
```

初始归档时为 `45/45 passed`，当前完整测试数以执行记录为准；退出码应为 0。
前提是已安装 `kernel/requirements.txt`；
测试会起子进程并在 `127.0.0.1` 回环端口监听，使用临时目录存放中间产物。
它验证的是内核与工具层的当前行为，**不校验本目录下任何 trace 文件的内容**。

### 二、trace 完整性校验（`Get-FileHash` 对照本清单 SHA256）

```powershell
Get-FileHash evidence\runs\*.json -Algorithm SHA256 | Format-Table Hash, Path -AutoSize
```

把每行 `Hash` 与上表 `sha256` 列逐字比对，全部一致才说明 trace 未被修改或误替换。
`run_tests.py` 通过不代表本目录里的 trace 可信，这一步才是证据完整性检查。

trace 由 `kernel/aiops/trace.py` 生成，schema 字段与 `kernel/aiops/trace.py` 的
`Step` / `Trace` 数据类一致。
