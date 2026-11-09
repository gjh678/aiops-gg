# W6 · 影子操作与可靠性

- 日期：2026-11-09
- 代码：`app/switches.py`、`app/api/system_routes.py`、`app/actions.py`、`app/worker.py`

## 三个独立开关

| 开关 | 默认 | 含义 |
|---|---|---|
| `AIOPS_AUTODIAGNOSE` | off | 告警自动进只读三岗 |
| `AIOPS_EXECUTION_MODE` | dry_run | 是否允许进入执行审批链 |
| `AIOPS_AUTO_REMEDIATE` | off | 无人工审批的自动写操作（固定 off） |

`can_execute` 需要 `EXECUTION_MODE=approval_required` **且** `ALLOW_EXECUTE=1` **且** `AUTO_REMEDIATE=off`，
诊断开关不会隐式打开写权限。`GET /api/system/switches` 回显有效值与告警，演示前可现场核对。

## 可靠性
- 事件队列持久化 + `recover_stale` 重启恢复；
- 失败退避 15s×2^n（上限 300s），超次 failed；
- 单事件超时 300s；每日预算闸门；
- 演练模式下 `force_dry_run` 保证即使误开 `ALLOW_EXECUTE` 也不会真执行。

## 测试
`tests/test_switches.py` 5 项：默认 dry_run、双开关才可执行、单开无效、自动修复阻断、诊断不推导执行。
