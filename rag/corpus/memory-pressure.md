# 内存不足与 OOM

## 现象

- 内存使用率持续上升，MemAvailable 低于 15%
- Swap 使用量快速增长
- 容器被 OOMKilled，反复重启
- 系统日志出现 `Out of memory: Killed process`
- 应用出现大量超时或连接失败

## 常见原因

1. **应用内存泄漏**：对象未释放、缓存无上限、连接未关闭
2. **tmpfs / 共享内存占满**：`/dev/shm` 被写满，这部分内存不可回收，容易被误判为泄漏
3. **页缓存堆积**：大量文件读写导致 Cached 很高，但**这部分可回收，不算真紧张**
4. **容器内存 limit 过低**：应用正常但被限制，触发 OOMKilled
5. **JVM 堆设置过大**：堆 + 元空间 + 直接内存超过容器 limit
6. **并发连接数暴增**：每个连接占一份缓冲区

## 排查步骤

1. 先看内存构成：区分 AnonPages（进程真实占用）、Cached（页缓存）、Shmem（tmpfs）、Slab
2. **如果 Shmem 很大**：检查 `/dev/shm` 使用量，确认是否有进程写了大量临时文件没清理
3. **如果 Cached 很大而 MemAvailable 尚可**：属于正常现象，不要误判为泄漏
4. 如果 AnonPages 持续增长：用进程工具按内存排序，定位到具体进程
5. 查容器的内存 limit 与实际使用：`container_memory_working_set_bytes`
6. 查 OOM 记录：`dmesg | grep -i "killed process"` 或 `journalctl -k | grep oom`

## 处置建议

- tmpfs 占满：清理 `/dev/shm` 下的残留文件
- 应用泄漏：有堆转储就分析，没有就先重启止血，同时加内存监控
- limit 过低：调大 `resources.limits.memory`，但注意节点总容量
- 页缓存高：不需要处置，Linux 会在需要时自动回收

## 验证方式

- MemAvailable 回到 30% 以上
- Swap 使用量不再增长
- 容器不再出现 OOMKilled 重启

## 相关指标

- `node_memory_MemAvailable_bytes` — 真正可用的内存（推荐用它算使用率）
- `node_memory_MemFree_bytes` — 未使用内存，**不含可回收缓存，用它算使用率会虚高**
- `node_memory_Shmem_bytes` — 共享内存 / tmpfs
- `container_memory_working_set_bytes` — 容器实际占用
