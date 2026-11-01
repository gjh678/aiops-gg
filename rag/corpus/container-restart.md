# 容器反复重启

## 现象

- 容器状态在 `Up` 和 `Exited` 之间反复切换
- `RestartCount` 持续增长
- Kubernetes 中显示 `CrashLoopBackOff`
- 服务间歇性不可用，上游出现 502 / 503

## 常见原因

1. **启动即崩溃**：配置错误、依赖服务未就绪、端口被占用
2. **健康检查失败**：liveness probe 阈值太严，服务还在预热就被判定死亡
3. **OOMKilled**：内存超过 limit 被内核杀掉，退出码 137
4. **依赖不可用**：数据库 / 缓存连不上，应用启动时直接退出
5. **镜像问题**：镜像不存在或架构不匹配
6. **权限问题**：挂载卷权限不足、非 root 用户无法写文件

## 排查步骤

1. 看容器退出码：`docker inspect <name> --format '{{.State.ExitCode}}'`
   - 137 = OOMKilled 或 SIGKILL
   - 143 = SIGTERM（正常停止）
   - 1 = 应用自身错误
2. 拉容器日志的最后 50–100 行，找启动阶段的报错
3. 查 dmesg 是否有 OOM 记录
4. 检查依赖服务是否可达（数据库、缓存、注册中心）
5. 检查健康检查配置：initialDelaySeconds 是否太短

## 处置建议

- 配置错误：修正配置并重建容器
- 依赖未就绪：加启动重试或依赖健康检查
- OOMKilled：调大内存 limit，或修复内存泄漏
- 探针过严：放宽 initialDelaySeconds / failureThreshold
- **不要只是反复 restart**，找不到退出码和日志，重启多少次都没用

## 验证方式

- 容器稳定运行超过 30 分钟，RestartCount 不再增长
- 服务健康检查持续通过
- 上游不再出现 5xx

## 相关命令

- `docker ps -a --format "table {{.Names}}\t{{.Status}}"` — 看状态与重启次数
- `docker logs --tail 100 <name>` — 取日志
- `docker inspect <name>` — 看退出码、OOMKilled 标记
