# ⑤ 复盘报告

现象：/cart 接口 5 分钟错误率 100%，全部返回 500；根因：carts-db（MongoDB）容器因磁盘写满退出，导致 carts 连接被拒并返回 500；处置：经审批后执行 docker restart carts-db，清理磁盘空间后容器恢复运行；验证：错误率降至 0.2%，P99 延迟恢复至 210ms；改进：后续需为 carts-db 所在磁盘配置 80% 水位告警，避免同类故障复发。

## 知识候选

```json
{
  "title": "carts-db 磁盘写满致 /cart 全量 500",
  "root_cause": "carts-db",
  "evidence_refs": [
    "E1"
  ]
}
```
