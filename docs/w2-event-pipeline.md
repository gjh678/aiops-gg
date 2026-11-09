# W2 · 自动开案最小闭环

- 日期：2026-11-09
- 对应方案：W2「自动开案最小闭环」；验收门 G2「自动事件」
- 代码：`app/events.py`、`app/policy.py`、`app/worker.py`、`app/api/event_routes.py`
- 开关：`AIOPS_AUTODIAGNOSE=off|on`（默认 off，只落库不烧模型）

## 1. 数据流

```
Alertmanager webhook
   → normalize（保留 labels.asset_id）
   → alerts.upsert（fingerprint 去重）
   → policy.decide（severity / asset_id / 持续时间）
   → EventStore.enqueue（SQLite，fingerprint 幂等）
   → DiagnosisWorker.claim（queued → running）
   → 三岗只读诊断（orchestrator.start）
   → 工单落盘 + 回填 alert.case_id
   → done（失败按次数退避重试，超次 failed）
```

**webhook 不再等待模型**：入队即返回 2xx，模型调用在 worker 里。

## 2. 事件状态机

| 状态 | 含义 | 迁移 |
|---|---|---|
| `queued` | 待诊断 | claim → running |
| `running` | 诊断中 | finish → done；fail → queued/failed |
| `done` | 已出工单（`case_id` 可回查） | 终态 |
| `failed` | 超过最大尝试次数 | 可手动 retry |
| `cancelled` | 告警在诊断完成前恢复 | 终态 |

同一 `fingerprint` 只允许一条 `queued/running`（部分唯一索引），重复告警只累加 `repeats`。

## 3. 策略（默认保守）

1. 只处理 `firing`；
2. 默认只接 `critical`（`AIOPS_AUTODIAGNOSE_MIN_SEVERITY` 可调）；
3. 持续时间 < 60s 的抖动先观察；
4. **没有 `asset_id` 标签不接**（进入标签治理，而不是猜资产）；
5. resolved 直接 `cancelled` 未完成事件，不再跑模型。

## 4. 接口

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/events` | 队列 + 统计 |
| GET | `/api/events/stats` | 各状态数量、开关状态 |
| GET | `/api/events/worker` | worker 是否在跑、今日成本、预算 |
| POST | `/api/events/{id}/retry` | 手动重试 |
| POST | `/api/events/scan` | 扫当前告警按策略入队（手动兜底，支持 `dry_run`） |

## 5. 可靠性

- SQLite WAL，`recover_stale()` 在 worker 启动时把卡住的 `running` 放回队列；
- 失败退避 `15s × 2^(n-1)`，上限 300s；
- `max_attempts` 默认 3，超次 `failed` 并保留 `last_error`；
- 事件与告警、工单三方通过 `alert_id` / `case_id` 互相可查。

## 6. 验收（G2）

| 项 | 证据 |
|---|---|
| 同 fingerprint 不重复开案 | `test_enqueue_and_dedupe` |
| 重启不丢任务 | `test_recover_stale` |
| 非合格告警不烧模型 | `test_skip_*`（severity/asset/持续时间） |
| 失败可重试、超次终止 | `test_fail_backoff` / `test_fail_exhaust` |
| 告警恢复取消事件 | `test_close_by_fingerprint` |
| worker 出工单 | `test_tick_creates_case` |

## 7. 已知边界

- worker 单并发（`interval` 串行），突发 50 条会排队；这是课程环境的刻意取舍；
- 预算闸门按「当日已花成本」暂停队列，不做事前预估；
- 事件表暂无 TTL 清理，数据量课程规模可接受。
