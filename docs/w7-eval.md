# W7 · 评测骨架与试点

- 日期：2026-11-09
- 用例集：`eval/w7/cases.json`（12 个，覆盖主机/容器/服务/依赖/网络/误报）
- 运行器：`scripts/run_w7_eval.py`（逐 case 调 `/api/team/run`，记录根因命中、置信度、成本、耗时）

## 试点结果（真实 DeepSeek，VM）

| 指标 | 值 |
|---|---|
| 运行 | 2 / 12 |
| 根因命中 | 2/2（100%） |
| 成本 | $0.1045（约 0.75 元） |
| 平均耗时 | 29.1 s |

报告：`eval/w7/report-*.md|json`

## 为什么没跑满 20×5

用户给的全程预算是 **5 元**（约 $0.69）。按实测单价 $0.05–0.07/例，100 次约 $5，超出预算 7 倍。
因此本轮只做「骨架 + 2 例试点」，不伪造 20×5 的统计结果。恢复预算后直接：

```bash
BASE_URL=http://192.168.1.4:8000 ACCESS_TOKEN=... \
  python scripts/run_w7_eval.py --limit 0 --budget-usd 0.5
```

## 写作边界

- 2 例命中**不能**写成「三岗根因准确率 100%」；
- 论文里应写「试点 n=2，仅验证链路可用」；
- 单 Agent / 无 RAG 对照组尚未实现。

## 全量怎么跑（预算到位后）

`eval/w7/cases.json` 只定义**评测口径**（query + 期望根因关键词），它不负责造故障。所以"跑满 12 例"= 逐个 case 注入 → 调 `/api/team/run` → 恢复。注入与恢复必须成对，否则后面的 case 会被上一个故障污染。

| case | 场景 | 注入 | 恢复 | 验证状态 |
|---|---|---|---|---|
| C01 | 抓取靶子不可达 | 默认就有 `demo-unreachable`（常驻 down） | — | 已实测 |
| C02 | CPU 打满 | `stress-ng --cpu 4 --timeout 300s` | 进程超时自退 | 未实测 |
| C03 | 内存压力 / OOM | `stress-ng --vm 2 --vm-bytes 6G --timeout 180s` | 自退 | 未实测 |
| C04 | 磁盘 90% | `fallocate -l 20G /tmp/fill.img` | `rm /tmp/fill.img` | 未实测 |
| C05 | 容器反复重启 | `docker update --restart=always ms-carts` + `docker kill ms-carts` | `docker update --restart=no ms-carts` + `docker start ms-carts` | 未实测 |
| C06 | 容器退出 | `docker stop ms-orders` | `docker start ms-orders` | 已实测（探测路径） |
| C07 | 前端 5xx | 需要业务侧故障注入接口 | 同左 | 未实现 |
| C08 | 延迟升高 | `tc qdisc add dev eth0 root netem delay 800ms` | `tc qdisc del dev eth0 root` | 未实测 |
| C09 | Redis 连接超时 | `docker stop ms-redis` | `docker start ms-redis` | 未实测 |
| C10 | DNS 失败 | `docker exec --privileged ms-carts sh -c 'echo 127.0.0.1 > /etc/resolv.conf'` | 重建容器 | 未实测 |
| C11 | 隧道抓取超时 | `systemctl stop cloud-tunnel`（VM） | `systemctl start cloud-tunnel` | 未实测 |

> C11 依赖 VM 本地的 `cloud-tunnel` systemd 单元；仓库目前只有文档引用，没有把该 unit 入库。答辩前需在 VM 上确认 `systemctl status cloud-tunnel` 存在，或改用“停止 node-exporter 容器”作为可复现的注入方式。
| C12 | 误报核实 | 不改任何东西（磁盘本就 24%） | — | 已实测（误报路径） |

跑法：

```bash
export BASE_URL=http://192.168.1.4:8000 ACCESS_TOKEN=$(cat .secrets/access_token.txt)
python scripts/run_w7_eval.py --limit 0 --budget-usd 0.8     # 单次上限已调到 $0.10
```

按实测单价 `$0.05–0.07/例`，12 例约 `$0.7`（≈5 元）。**当日预算闸门是 `$1.00`**，跑之前先看
`GET /api/system/switches` 的 `cost_today_usd`，别在演示前把预算烧在评测上。
