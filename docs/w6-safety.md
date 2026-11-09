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
- 单事件超时 300s；单次运行预算 `$0.10`（实测一次三岗+16 次工具调用约 `$0.06`，原来的 `$0.05` 会把正常诊断掐断）、每日 `$1.00` 闸门；
- 演练模式下 `force_dry_run` 保证即使误开 `ALLOW_EXECUTE` 也不会真执行。

## 测试
`tests/test_switches.py` 5 项：默认 dry_run、双开关才可执行、单开无效、自动修复阻断、诊断不推导执行。

## 令牌与 webhook 鉴权（2026-11-10）

- 云端 47.99.2.222 的 `ACCESS_TOKEN` 已轮换：旧值 `403`、新值 `200`、无令牌 `401`（实测）；
- Alertmanager → 平台 webhook 从 `?token=` 改为 `Authorization: Bearer`：URL 会进 nginx/容器访问日志与截图，查询参数不是放密钥的地方；
- 轮换脚本化：备份 `.env` 与 `alertmanager.yml`（600），`amtool check-config` 通过后才重启，失败自动回滚；
- 新令牌只落在云端 `.env`（600）与本机 `.secrets/`（gitignore），不入库、不进文档；
- 仍未做：GitHub PAT 撤销（需人工在后台操作）、令牌定期轮换的自动化（当前是手动 + 脚本）。
