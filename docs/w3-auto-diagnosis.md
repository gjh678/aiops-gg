# W3 · 自动只读三岗

- 日期：2026-11-09
- 验收门：G3（诊断质量）/ G4（处置安全的前提）
- 代码：`app/worker.py`、`app/main.py`（lifespan）、`app/api/event_routes.py`
- 实测工单：`C20261109-233435-4b65`

## 1. 行为

1. worker 从 `events` 表取 `queued` 事件（单并发）；
2. 用告警内容拼只读指令（明确写"不要执行任何写操作"）；
3. `orchestrator.start()` 跑调度 → 诊断 → 处置三岗，停在 `awaiting_approval`；
4. 工单落盘、回填 `alert.case_id`、事件置 `done`；
5. 失败按退避重试，超次 `failed`；单事件超时 300s；每日预算闸门。

**worker 没有执行工具**：只读工具集由 `team/roles.READ_ONLY_TOOLS` 限定，写操作必须人工审批。

## 2. 实测（VM，真实 DeepSeek）

| 时间 | 事件 |
|---|---|
| 23:34:34 | Alertmanager 投递 InstanceDown（asset_id=host-vm-01） |
| 23:34:34 | 策略通过 → 入队 |
| 23:34:34 | worker claim（attempt 1） |
| 23:35:00 | 工单 `C20261109-233435-4b65` 生成，状态 `awaiting_approval` |
| 成本 | $0.0389（约 0.28 元） |

工单内容：根因 `demo-unreachable`，置信度 0.86，证据 7 条、未证实项 4 条；
处置方案只给 `ss -lntp`、`docker ps -a` 等只读核查，没有写命令。

## 3. 失败与边界

| 场景 | 行为 |
|---|---|
| LLM 不可用 / 超时 | `fail()` 退避重试，超次 `failed`，`last_error` 可查 |
| 三岗中止（aborted） | 视为失败，事件重试 |
| 预算用尽 | worker 暂停取活，事件留在 `queued`，`/api/events/worker` 可见原因 |
| 告警在诊断中恢复 | `close_by_fingerprint` 把事件置 `cancelled` |

## 4. 未覆盖

- 多并发 worker（当前单并发，突发会排队）；
- 诊断质量的系统性评测（W7 的 case set 才能回答 Top-1 准确率）；
- 模型成本上限只在「事件级」记账，未在调用前硬性截断。
