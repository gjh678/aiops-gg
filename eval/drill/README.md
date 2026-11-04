# 故障演练驱动（真实注入 → 真实告警 → 平台处置）

这是 2026-11-04 演练用的原始脚本，用于复现「真实故障注入、真实告警、真实验证」，
不是 mock，也不直接调用 webhook 伪造告警。

## 文件

| 文件 | 作用 |
|---|---|
| `drill.py` | 故障注入 / 清理 / PromQL 查询；所有负载都可由 pid 或 systemd unit 精确回收 |
| `run_case.py` | 单条闭环：注入 → 等告警 → 诊断 → 审批 → 执行 → 采证 → 关单 → 清理 |
| `batch.py` | 批量跑一组场景，逐条落盘 JSON |
| `paper_stats.py` | 从 results/*.json 汇总论文用的统计指标 |

## 依赖

- 目标机已部署平台：`http://127.0.0.1:8000`
- Prometheus 在 `127.0.0.1:9090`，告警规则见 `deploy/monitoring/rules.yml`
- Alertmanager 已把 webhook 指向平台
- `stress-ng`、`fallocate`、`systemd-run`、`python3` 可用
- **脚本默认以 `/root/drill` 为工作目录**；如换目录，设置 `DRILL_HOME`

## 用法

```bash
# 单条
export AIOPS_ACCESS_TOKEN='<平台 ACCESS_TOKEN>'
python3 run_case.py io_high --wait-fire 260

# 批量
python3 batch.py instance_down io_high ctx_switch oom_kill

# 低危 / 高危全集
python3 batch.py low
python3 batch.py high
```

结果写入 `$DRILL_HOME/results/*.json`，日志追加到 `$DRILL_HOME/run.log`。

## 安全边界

- 内存类负载用 systemd `MemoryMax` 限住，越界只会杀自己，不会拖垮主机；
- 磁盘填充上限停在 87%，不会真的写满根分区；
- `run_case.py` 的 `PROTECTED` 列表拒绝把 `docker stop/restart` 指向
  Prometheus / Alertmanager / Grafana；
- 注入函数都有对应的清理函数，`batch.py` 每条结束都会清理，异常时也会尝试清理。

## 2026-11-04 第二轮回归

第二轮只跑 4 个代表性场景，验证两项修复：

| 场景 | 验证目标 |
|---|---|
| `instance_down` | 平台自动执行 `docker start` + 探针验证 + 关单 |
| `io_high` | 上一轮卡住的 `rate[2m]` 采证窗口 |
| `ctx_switch` | 上一轮卡住的上下文切换采证 |
| `oom_kill` | 上一轮卡住的 `increase[10m]` 采证 |

原始 10 条低危 / 10 条高危的全量脚本仍是 `batch.py low|high`。
