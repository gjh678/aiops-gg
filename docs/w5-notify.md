# W5 · 通知与 MCP 问答（第一版）

- 日期：2026-11-09
- 代码：`app/notify.py`、`app/api/notify_routes.py`
- 渠道：`mock` / `feishu` / `wecom`

## 已实现
- 统一 `send(channel,text,alert_id)`，飞书支持 HMAC-SHA256 签名；
- 每次发送写 `ops/state/notify.jsonl`（时间、渠道、状态码、错误），可回读；
- 未配置 webhook 自动降级 mock，**不会对外发消息**；
- `POST /api/notify/test`、`GET /api/notify/log`。

## 未实现（需要你提供凭据/授权）
- 真实飞书/企微群 webhook 与送达验证；
- MCP 问答的 user/asset scope 与越权测试（`mcp_servers/aiops_tools.py` 目前是只读工具集，未接用户身份）。

## 验收
`tests/test_notify.py`：签名与参考实现一致、payload 结构、mock 落日志、未知渠道拒绝。
