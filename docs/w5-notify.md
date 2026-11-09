# W5 · 通知与 MCP 问答

- 日期：2026-11-09 首版，2026-11-10 补 MCP 作用域与越权测试
- 代码：`app/notify.py`、`app/api/notify_routes.py`、`mcp_servers/aiops_tools.py`、`tools/scope.py`
- 渠道：`mock` / `feishu` / `wecom`

## 1. 通知

已实现：
- 统一 `send(channel,text,alert_id)`，飞书支持 HMAC-SHA256 签名；
- 每次发送写 `ops/state/notify.jsonl`（时间、渠道、状态码、错误），可回读；
- 未配置 webhook 自动降级 mock，**不会对外发消息**；
- `POST /api/notify/test`、`GET /api/notify/log`。

未实现（需要外部凭据）：真实飞书/企微群 webhook 与送达验证。目前只验证到"签名与 payload 结构正确 + 落日志"，**没有真实群消息截图**，文档与答辩里不得声称"已打通飞书通知"。

## 2. MCP 问答与作用域（本次补齐）

### 2.1 为什么作用域要做在 MCP 层

工具进程是"全量只读"，而接入方可能是"只看某台机器"的客户端。把过滤写在每个工具里，工具就分裂成两套语义，且容易漏；MCP 是**进程边界**，在边界上统一裁一次数据最省心。

### 2.2 生效方式

```bash
# 全量（默认，单机演示）
python mcp_servers/aiops_tools.py

# 只允许看 lab VM 与 orders 服务
python mcp_servers/aiops_tools.py --scope asset:host-vm-01,service:svc-orders
# 等价环境变量
AIOPS_MCP_SCOPE=asset:host-vm-01,service:svc-orders python mcp_servers/aiops_tools.py
```

- 语法：`asset:<id>` / `host:<id>` / `service:<id>` / `svc:<id>`，逗号或分号分隔；不带前缀时按命名约定推断（`svc-*` 归服务，其余归资产）。
- 生效面：`query_metrics` 的序列、`query_logs` 的日志、`get_targets` 的目标、`get_alerts` 的告警，全部按 `asset_id` / `service` 标签过滤。
- **默认拒绝**：没有任何归属标签的对象（例如 `job=prometheus` 自抓）在启用作用域后不返回。报错会泄露"存在但你不能看"，所以选择静默不返回。
- 容器类工具（`list_containers` / `get_container_logs`）只能看本机，作用域不含 `AIOPS_SELF_ASSET_ID`（默认 `host-vm-01`）时直接拒绝调用。

### 2.3 越权测试

`tests/test_mcp_scope.py`：
- 纯函数层：解析、四类结构过滤、无归属对象默认拒绝；
- 进程层：带 `--scope` 真起 MCP 子进程，调用 `list_containers` / `get_container_logs` 必须返回 `ok:false` 且错误信息含"越权"；
- 工具清单在有无作用域时保持一致（作用域只裁数据，不改能力面）。

## 3. 验收

- `tests/test_notify.py`：签名与参考实现一致、payload 结构、mock 落日志、未知渠道拒绝；
- `tests/test_mcp_server.py`：MCP 工具清单（11 个）与 schema；
- `tests/test_mcp_scope.py`：9 项作用域/越权断言。
