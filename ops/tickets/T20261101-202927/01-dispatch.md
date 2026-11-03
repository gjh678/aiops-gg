# ① 调度岗 · 分级与派单

- 工单：`T20261101-202927`
- 告警：告警：/cart 接口 5 分钟错误率 100%，全部返回 500
- 岗位运行：`T20261101-202927/intake`
- 状态：成功（fixture）
- 耗时：0 ms / 令牌：0 / 成本：$0.0000

## 结论摘要

告警：/cart 接口 5 分钟错误率 100%，全部返回 500

## 结构化产出

```json
{
  "synthetic_fixture": true,
  "fixture": "carts-db-500",
  "priority": "P1",
  "affected_services": [
    "carts",
    "carts-db"
  ],
  "summary": "carts-db 容器已退出；carts 因连接数据库被拒返回 500",
  "evidence_refs": [
    "fixture://telemetry.json"
  ]
}
```
