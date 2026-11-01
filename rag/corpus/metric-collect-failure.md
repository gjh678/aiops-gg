# 监控采集异常（抓取目标不可达）

## 现象

- Prometheus 的 `up == 0`，或 targets 页面显示 DOWN
- 指标出现断档，图表出现空白
- `InstanceDown` 告警触发
- 其他指标看起来"正常"，其实是查不到数据

## 常见原因

1. **exporter 进程挂了**：node-exporter、cadvisor 容器退出
2. **端口不通**：防火墙规则变更、安全组收紧、exporter 端口未监听
3. **配置错误**：scrape_configs 里地址写错、端口写错
4. **采集超时**：目标响应慢，超过 scrape_timeout
5. **网络分区**：跨机房 / 跨 VPC 链路中断

## 为什么这类故障特别危险

**采集断了，比服务挂了更难发现。**
因为监控里所有指标都"看起来正常"——不是真的正常，而是**根本没数据**。
agent 如果直接读指标而不先检查 `up`，会把"没有数据"误判为"资源充足"。

所以排查的第一步永远是：**确认采集链路是否健康。**

## 排查步骤

1. 查 `get_targets`：哪些 job / instance 是 down 的
2. 看 target 的 `lastError` 字段，通常直接写明 `connection refused` / `context deadline exceeded`
3. 在 Prometheus 所在主机上 curl 目标：`curl http://<instance>/metrics`
4. 检查 exporter 容器是否运行、端口是否监听
5. 检查安全组 / 防火墙规则是否变化
6. 检查 scrape_timeout 与目标响应时间

## 处置建议

- exporter 挂了：重启容器，并查它为什么退出
- 端口不通：恢复网络策略，或修正配置
- 超时：调大 scrape_timeout，或减少采集指标数量
- 配置错误：修正 scrape_configs 并 reload Prometheus

## 验证方式

- `up == 1` 恢复到全部目标
- 指标重新有数据点
- InstanceDown 告警自动恢复

## 相关指标

- `up` — 1 表示抓取成功，0 表示失败
- `scrape_duration_seconds` — 抓取耗时
- `scrape_samples_scraped` — 抓到的样本数
