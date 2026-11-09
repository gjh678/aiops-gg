# 自动开案：网络设备不可达（真实 LLM 三岗）

- case_id: `C20261110-013734-948d`
- 触发告警: 【告警】SnmpTargetDown（critical）
- 资产: net-sw-01 / 实例 172.28.0.10:161
- 优先级: P1 | 状态: awaiting_approval
- 创建: 2026-11-10T01:37:34+08:00 更新: 2026-11-10T01:38:03+08:00
- 总成本: $0.0664（三岗合计）

| 岗位 | 耗时ms | tokens | cost(USD) | 工具调用数 |
|---|---|---|---|---|
| review_dispatch | 1620 | 733 | 0.0010 | 0 |
| diagnosis | 19128 | 52940 | 0.0588 | 16 |
| remediation | 8271 | 4018 | 0.0066 | 0 |

## 诊断结论

- root_cause: `net-sw-01`
- confidence: 0.86
- summary: 未发现采集侧故障，根因指向被监控设备 net-sw-01（172.28.0.10）自身整体失联。证据链：约 17:31 起，ICMP 探测 probe_success 由 1 变为 0 并持续，probe_icmp_duration_seconds 的 rtt 由约 0.08ms 直接归零（100% 丢包），探测总耗时从 0.2ms 跳到 9.5s 超时；同一时刻 SNMP 采集 up{job=assets-snmp} 由 1 变为 0，snmp-exporter 日志报 'scrape cancelled after 10.00189865s (possible timeout)'，属超时而非认证失败/ACL 拒绝。反证采集侧正常：assets-probe-icmp 三个目标中 host-cloud-01、host-vm-01 的 up 仍为 1（count=3 中 2 个非本设备目标健康），Prometheus/Grafana 容器 running，说明探测链路与采集器本身无异常。ICMP 与 SNMP 同时中断且 RTT 归零，符合设备断电、上联链路中断或管理面整体不可达，而非单
- 工具序列: get_targets, get_alerts, query_metrics, query_metrics, query_metrics, query_metrics, query_metrics, query_metrics, query_metrics, query_metrics, list_containers, search_knowledge, query_logs, query_logs, query_metrics, query_metrics

## 处置方案（仅建议，未执行）

根因指向被监控网络设备 net-sw-01（172.28.0.10）整体失联，采集侧无故障；本机侧只能做只读复核与连通性验证，恢复动作需现场或带外人工介入，禁止在本机执行任何写操作

- S1 复核本机到设备的管理面连通性
  - 命令: `ping -c 4 172.28.0.10`
  - 风险: 低 / 回滚: 只读命令，无需回滚

- S2 复核 SNMP 端口可达性
  - 命令: `ss -uan`
  - 风险: 低 / 回滚: 只读命令，无需回滚

- S3 确认本机路由与出口接口状态
  - 命令: `ip route get 172.28.0.10`
  - 风险: 低 / 回滚: 只读命令，无需回滚

- S4 确认采集组件仍健康（备选复核）
  - 命令: `docker ps`
  - 风险: 低 / 回滚: 只读命令，无需回滚
