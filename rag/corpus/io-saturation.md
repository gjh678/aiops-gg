# 磁盘 IO 饱和

## 现象

- iowait 占比明显升高（超过 20%）
- 应用读写变慢，尤其是数据库类服务
- load average 升高，但 CPU user 占用不高
- 磁盘队列长度（avgqu-sz）变大

## 常见原因

1. **大量小文件读写**：日志狂写、临时文件反复创建删除
2. **数据库全表扫描或大事务**：慢查询拖垮 IO
3. **备份任务与业务高峰重叠**
4. **磁盘本身性能不足**：云盘 IOPS 有上限，突发额度用尽
5. **swap 抖动**：内存不足时频繁换页，表现也是 IO 高
6. **容器层写放大**：overlay 文件系统上的大量写操作

## 排查步骤

1. 先确认 iowait 是否真的高：`avg(rate(node_cpu_seconds_total{mode="iowait"}[1m])) * 100`
2. 用进程工具按 IO 排序列出进程（`iotop` 或读 `/proc/<pid>/io`）
3. 区分是**顺序大 IO**（备份）还是**随机小 IO**（数据库）
4. 检查是否伴随 swap 使用增长——如果是，根因其实是内存不足
5. 查云盘监控，确认是否触发了 IOPS 上限

## 处置建议

- 备份/批处理：错峰执行，或限速（`ionice`）
- 数据库慢查询：加索引、拆分大事务
- swap 抖动：先解决内存问题，IO 是被牵连的
- 云盘瓶颈：升级磁盘类型（ESSD）或做读写分离
- 不要盲目重启，先定位是哪个进程在写

## 验证方式

- iowait 回落到 5% 以下
- 数据库查询延迟恢复正常
- 磁盘队列长度下降

## 相关指标

- `node_cpu_seconds_total{mode="iowait"}` — IO 等待时间占比
- `node_disk_io_time_seconds_total` — 磁盘忙碌时间
- `node_disk_read_bytes_total` / `node_disk_written_bytes_total` — 读写吞吐
