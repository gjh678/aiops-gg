# CPU 使用率过高

## 现象

- 主机 CPU 使用率持续高于 80%，或直接打满 100%
- load average（1 分钟）超过 CPU 核数
- 业务接口响应变慢，P99 延迟上升
- 容器可能因 CPU 超限被 throttle

## 常见原因

1. **应用层死循环**：正则回溯、无限重试、递归没有出口
2. **流量突增**：促销、爬虫、突发并发
3. **批处理任务集中执行**：定时任务、数据导出、报表计算
4. **容器 CPU limit 设置过低**：应用本身正常，但被限制后不断 throttling，表现为延迟高
5. **异常进程**：挖矿木马、失控的脚本
6. **GC 压力**：JVM full GC 频繁，CPU 被垃圾回收吃掉

## 排查步骤

1. 用进程工具按 CPU 排序列出前几名，确认是高占用进程是业务进程还是未知进程
2. 如果进程是 java，看 GC 日志；如果是 python/node，看是否有死循环
3. 查询容器 CPU throttling 指标：`container_cpu_cfs_throttled_seconds_total`
4. 对比 load average 和核数：load 高但 CPU 不高，说明在等 IO 或锁
5. 查是否有定时任务与当前时间点重合

## 处置建议

- 未知进程且 CPU 打满：立即隔离（kill 前先确认不是业务进程），并排查入侵
- 业务进程死循环：回滚到上一个版本，或重启实例止血
- 流量突增：限流 + 扩容，优先保证核心链路
- limit 过低：调整 resources.limits.cpu，但不要超过节点容量
- 处置动作需要人工审批，尤其涉及 kill 进程和重启服务

## 验证方式

- CPU 使用率回落到基线（通常低于 40%）
- 接口 P99 恢复到正常区间
- 容器不再出现 throttling

## 相关指标

- `node_cpu_seconds_total{mode="idle"}` — 用于计算忙碌率
- `node_load1` — 1 分钟负载
- `container_cpu_cfs_throttled_seconds_total` — 容器被限流的时间
