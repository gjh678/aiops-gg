# ③ 处置岗 · 方案（待人工审批）

- 工单：`T20261101-202927`
- 告警：告警：/cart 接口 5 分钟错误率 100%，全部返回 500
- 岗位运行：`T20261101-202927/remediation`
- 状态：成功（fixture）
- 耗时：0 ms / 令牌：0 / 成本：$0.0000

## 结论摘要

处置方案已生成，等待人工审批；未执行任何命令

## 结构化产出

```json
{
  "synthetic_fixture": true,
  "requires_approval": true,
  "risk": "medium",
  "steps": [
    {
      "id": "S1",
      "title": "恢复 carts-db 容器",
      "action": "清理磁盘后重启 carts-db 容器",
      "command": "docker restart carts-db",
      "why": "容器已退出，carts 无法建立数据库连接",
      "expected": "carts-db 状态变为 running，/cart 恢复 200",
      "rollback": "若重启后仍失败，保留退出日志并回滚到上一镜像版本",
      "risk": "medium"
    }
  ],
  "approval_items": [
    {
      "id": "A1",
      "step_ref": "S1",
      "command": "docker restart carts-db",
      "impact": "购物车读写短暂不可用（约 30 秒）",
      "precondition": "确认磁盘空间已释放",
      "rollback": "保留容器与镜像，失败时回滚上一版本",
      "residual_risk": "重启后仍因磁盘写满退出",
      "risk": "medium"
    }
  ],
  "followups": [
    {
      "id": "FU1",
      "title": "增加磁盘水位监控",
      "action": "为 carts-db 所在盘配置 80% 告警",
      "why": "避免同类故障再次发生",
      "risk": "low",
      "blocking": false
    }
  ],
  "excluded_actions": [
    {
      "id": "X1",
      "action": "自动删除 /data/db 下的 WiredTiger 数据文件或 journal 以释放空间",
      "reason": "可能破坏 MongoDB 数据一致性与副本集状态，必须先备份并由人工确认，禁止自动执行"
    }
  ],
  "executed": false,
  "summary": "处置方案已生成，等待人工审批；未执行任何命令"
}
```
