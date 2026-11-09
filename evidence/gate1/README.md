# G1 证据包 · 多源采集 + 网络设备 + 平台托管

- 采集时间：2026-11-10 01:40–01:44 CST（VM 重启后采，证明是"自恢复后的状态"而非手工拉起的临时态）
- 环境：VM `gjh@192.168.1.4`（6C/11G，Ubuntu），云主机 `47.99.2.222` 经 SSH 隧道只读纳管
- 代码基线：GitHub `gjh678/aiops-gg`，本轮提交见 `git log`

## 1. 验收点与证据文件

| 验收点 | 结论 | 证据 |
|---|---|---|
| 三类采集面并存且互不串线 | 16 个目标，15 up、1 个故意 down；无无标签目标 | `targets.txt` |
| 网络设备走 SNMP（不是 node-exporter） | net-sw-01 以 if_mib 采集，4 个接口可见 | `snmp-if.txt` |
| 接口 down 能出告警 | `ifOperStatus{ifDescr="wan0"}=2` → InterfaceDown 送达 Alertmanager | `alerts-net-sw.txt` |
| 设备失联能自动开案 | SnmpTargetDown(critical) → 事件队列 → 三岗 → 工单 P1 | `ticket-net-sw.md` |
| 平台进程被托管 | systemd `enabled + active`，`Restart=always`，重启后自动起来 | `platform-systemd.txt` |
| 生产默认不写 | `execution_mode=dry_run`、`allow_execute=false`、`can_execute=false` | `platform-systemd.txt` |

## 2. 本轮实测时间线（2026-11-10 凌晨）

```
01:29  平台从裸 uvicorn 迁到 systemd（enabled，Restart=always）
01:30  docker exec net-snmpd ip link set wan0 down        # 注入接口 down
01:31  InterfaceDown(warning) 进入平台（按策略只记录，不自动开案）
01:32  恢复 wan0 up；告警 resolved
01:33  docker stop net-snmpd                               # 注入设备整体失联
01:34  SnmpTargetDown / ProbeFailed 均 critical，进入 firing
01:37  Alertmanager 重发（repeat_interval=5m）→ 事件入队
01:37  自动开案 C20261110-013734-948d（P1，awaiting_approval）
01:38  docker start net-snmpd → 两条 critical 告警 resolved
01:40  重启 VM（验证自恢复）
01:41  systemd 拉起平台（01:40:37），15 个容器全部自动回来
01:42  16 个抓取目标：15 up + 1 个故意 down
```

## 3. 关键数字（可直接写进论文/答辩）

- 三岗耗时：review_dispatch 1.6s / diagnosis 19.1s / remediation 8.3s，合计约 29s；
- 成本：`$0.0664`（diagnosis `$0.0588`，占绝大部分）；
- 诊断工具调用 16 次：`get_targets`、`get_alerts`、`query_metrics`×9、`list_containers`、`search_knowledge`、`query_logs`×2；
- 诊断结论：`root_cause=net-sw-01`，`confidence=0.86`，并用 ICMP 探测与 SNMP 抓取同时中断、`probe_icmp rtt 归零`、采集侧其他目标仍 up 三条证据互相印证；
- 处置方案：3 步全部为只读复核（`ping` / `ss` / `ip route get`），未执行任何写操作，符合 dry_run 约束。

## 4. 复现命令

```bash
# 采集面
curl -s localhost:9090/api/v1/targets | jq -r '.data.activeTargets[] | [.labels.job,.labels.instance,.labels.asset_id,.health] | @tsv'

# 接口 down 注入 / 恢复
docker exec net-snmpd ip link set wan0 down && sleep 90 && docker exec net-snmpd ip link set wan0 up

# 设备失联注入 / 恢复
docker stop net-snmpd && sleep 300 && docker start net-snmpd

# 平台进程
systemctl is-enabled aiops-platform && systemctl status aiops-platform --no-pager
```

## 5. 云端安全加固（同一晚完成）

| 项目 | 结果 | 证据 |
|---|---|---|
| 访问令牌轮换 | 旧令牌 403 / 新令牌 200 / 无令牌 401 | `security-token-rotation.txt` |
| webhook 鉴权改 Bearer | 令牌不再出现在 URL（原来在 `?token=`，会进访问日志与截图） | 同上 |
| 端到端连通性 | 注入 `TokenRotateCheck` 后 12s 内进入平台告警流 | 同上 |
| 配置校验 | `amtool check-config` SUCCESS | 同上 |

新令牌只写在本机 `D:/aiops-gg/.secrets/`（gitignore 覆盖）与云端 `/root/aiops/.env`（600）；两者都不入库。
**遗留**：GitHub 上曾暴露的 PAT 需要在 GitHub 后台手工撤销（本机无凭据、无网络权限，Agent 代做不了）。

## 6. 未覆盖（不要在这份证据上外推）

- 真实物理交换机未接入，只有 IF-MIB，没有厂商私有 MIB；
- SNMPv3 未启用（lab 内网用 v2c 只读 community）；
- 飞书/企微真实群消息未验证（缺凭据），只有 mock 与签名单测；
- W7 全量评测未跑满（预算限制），试点 n=2。
