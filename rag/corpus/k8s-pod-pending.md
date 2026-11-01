# Pod 一直 Pending

## 现象

- Pod 状态长期停在 `Pending`，不进入 Running
- `kubectl describe pod` 的 Events 里显示调度失败
- 节点资源看起来还有余量，但就是调度不上去

## 常见原因

1. **资源不足**：节点的可分配资源小于 Pod 的 requests
2. **污点与容忍不匹配**：节点有 taint，Pod 没有对应 toleration
3. **节点亲和性/反亲和性限制**：Pod 要求必须调度到某类节点
4. **PVC 未绑定**：Pod 挂载的存储卷还没准备好
5. **节点不可调度**：被 cordon 或处于 NotReady

## 排查步骤

1. `kubectl describe pod <name>` 看 Events 最后几行——调度失败的原因直接就写在里面
2. 常见提示：
   - `Insufficient cpu/memory` → 资源不够
   - `node(s) had taint` → 污点问题
   - `pod has unbound immediate PersistentVolumeClaims` → 存储问题
3. `kubectl describe node <node>` 看 Allocatable 和 Allocated resources
4. 检查节点状态：`kubectl get nodes`

## 与"容器反复重启"的区别

- **Pending**：Pod 还没被调度到节点上，**镜像都没拉，容器没创建**
- **CrashLoopBackOff**：已经调度并启动过，是运行期崩溃

一个是"没地方跑"，一个是"跑起来就挂"，排查方向完全不同。

## 处置建议

- 资源不足：降低 requests、扩容节点、或清理无用 Pod
- 污点：加 toleration，或调整节点标签
- 亲和性：放宽约束
- PVC：检查 StorageClass 和 PV 是否可用

## 验证方式

- Pod 从 Pending 变为 Running
- Events 里不再出现调度失败
