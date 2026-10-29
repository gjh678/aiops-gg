# AIOps MCP 工具服务（W6）

## 暴露范围

| MCP 工具 | 风险 | 用途 |
|---|---|---|
| `query_prometheus` | 只读 | 查询 PromQL 指标 |
| `docker_ps` | 只读 | 查看容器状态 |
| `read_logs` | 只读 | 读取容器最近日志 |
| `curl_endpoint` | 只读 | 探测 HTTP 状态码 |
| `search_knowledge` | 只读 | 检索本地历史工单知识库（BM25 + hashing 向量 + RRF，带引用） |

`docker_restart` 故意不暴露。MCP 客户端只能取证，不能借协议绕过写操作审批。
`search_knowledge` 只读 `<repo>/ops/kb` 本地文件，不联网；当前使用的是本地混合检索
MVP，hashing embedder 仅测试用，生产语义 embedding 尚待接入。

## 本机 stdio

MCP 宿主配置中的 `command` 和 `args` 应写绝对路径：

```json
{
  "mcpServers": {
    "aiops-ops": {
      "command": "C:/Users/高景皓/Desktop/AIops毕设/.venv/Scripts/python.exe",
      "args": [
        "C:/Users/高景皓/Desktop/AIops毕设/kernel/mcp_servers/ops_server.py"
      ]
    }
  }
}
```

stdio 模式下不要向标准输出打印日志，否则会污染 JSON-RPC 帧。

## Streamable HTTP

```powershell
.\.venv\Scripts\python.exe kernel\mcp_servers\ops_server.py `
  --transport streamable-http --host 127.0.0.1 --port 8765
```

客户端 URL 为 `http://127.0.0.1:8765/mcp`。默认只监听回环地址；若要跨机访问，
必须先加认证并限制防火墙来源，不能直接绑定 `0.0.0.0` 裸奔。

## 前置条件

`query_prometheus` 默认访问 `http://localhost:9090`，因此本机需先建立 SSH 隧道：

```powershell
ssh -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 ubuntu@101.34.27.38
```

`docker_ps`、`read_logs`、`curl_endpoint` 通过 `AIOPS_SSH_HOST` 访问被观测机。
它们有 Pydantic 参数校验、单次超时和最多两次瞬时失败重试；只读且幂等的调用还会
合并同时发生的完全相同请求。
