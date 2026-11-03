# ② 诊断岗 · 根因与证据

- 工单：`T20261101-202927`
- 告警：告警：/cart 接口 5 分钟错误率 100%，全部返回 500
- 岗位运行：`T20261101-202927/diagnosis`
- 状态：成功（fixture）
- 耗时：0 ms / 令牌：0 / 成本：$0.0000

## 结论摘要

carts-db（MongoDB）容器因磁盘写满退出，carts 连接数据库被拒后返回 500

## 结构化产出

```json
{
  "synthetic_fixture": true,
  "root_cause": "carts-db",
  "confidence": 0.95,
  "summary": "carts-db（MongoDB）容器因磁盘写满退出，carts 连接数据库被拒后返回 500",
  "findings": [
    {
      "id": "F1",
      "claim": "carts-db 容器处于 exited 状态",
      "support_evidence_refs": [
        "E2"
      ],
      "confidence": 0.95
    },
    {
      "id": "F2",
      "claim": "carts 日志出现 connection refused，指向 carts-db",
      "support_evidence_refs": [
        "E5"
      ],
      "confidence": 0.9
    }
  ],
  "unverified": [
    "磁盘空间是否已清理：fixture 不含实时文件系统数据"
  ],
  "evidence": [
    {
      "id": "E1",
      "by_role": "诊断岗",
      "at": "2026-10-29T21:00:00+08:00",
      "source": "tool",
      "tool": "fixture:container_status",
      "command": null,
      "summary": "carts 状态=running（退出码 -）",
      "raw_ref": "fixture://telemetry.json#container_status",
      "sha256": null
    },
    {
      "id": "E2",
      "by_role": "诊断岗",
      "at": "2026-10-29T21:00:00+08:00",
      "source": "tool",
      "tool": "fixture:container_status",
      "command": null,
      "summary": "carts-db 状态=exited（退出码 1）",
      "raw_ref": "fixture://telemetry.json#container_status",
      "sha256": null
    },
    {
      "id": "E3",
      "by_role": "诊断岗",
      "at": "2026-10-29T21:00:00+08:00",
      "source": "tool",
      "tool": "fixture:metrics",
      "command": null,
      "summary": "up {'job': 'carts-db'} = 0",
      "raw_ref": "fixture://telemetry.json#metrics",
      "sha256": null
    },
    {
      "id": "E4",
      "by_role": "诊断岗",
      "at": "2026-10-29T21:00:00+08:00",
      "source": "tool",
      "tool": "fixture:metrics",
      "command": null,
      "summary": "http_requests_total {'service': 'carts', 'status': '500'} = 148",
      "raw_ref": "fixture://telemetry.json#metrics",
      "sha256": null
    },
    {
      "id": "E5",
      "by_role": "诊断岗",
      "at": "2026-10-29T21:00:00+08:00",
      "source": "tool",
      "tool": "fixture:logs",
      "command": null,
      "summary": "carts 日志：GET /cart 500 12ms",
      "raw_ref": "fixture://telemetry.json#logs.carts",
      "sha256": null
    },
    {
      "id": "E6",
      "by_role": "诊断岗",
      "at": "2026-10-29T21:00:00+08:00",
      "source": "tool",
      "tool": "fixture:logs",
      "command": null,
      "summary": "carts-db 日志：2026-10-29T21:00:00.000+0800 E STORAGE [initandlisten] WiredTiger error (28) [1698555600:1][12345:0x7f0a], __posix_open_file, 820: /data/db/WiredTiger.wt: handle-open: open: No space left on device",
      "raw_ref": "fixture://telemetry.json#logs.carts-db",
      "sha256": null
    }
  ]
}
```
