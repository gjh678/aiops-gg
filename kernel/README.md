# kernel

`kernel/` 是当前项目主线：不依赖现成 Agent 框架黑盒执行器的自研 ReAct 内核。

## 目录

| 路径 | 作用 |
|---|---|
| `aiops/loop.py` | 思考、工具调用、观察、终止判断的主循环 |
| `aiops/context.py` | 原始数据落盘、摘要和结构化草稿 |
| `aiops/termination.py` | 步数、预算、超时和重复动作终止 |
| `aiops/llm/` | 模型适配、成本账本 |
| `aiops/tools/` | 工具契约、三级风险闸门、超时、重试和幂等 |
| `aiops/trace.py` | 决策轨迹落盘 |
| `mcp_servers/` | 只读运维工具的 MCP 服务 |
| `tests/run_tests.py` | 不联网的单元与协议回归测试 |
| `data/` | 运行产生的 trace 和原始遥测，不进入版本库 |

## 运行

```powershell
.\.venv\Scripts\python.exe kernel\tests\run_tests.py
.\.venv\Scripts\python.exe kernel\demo.py --check
```

真实模型调用：

```powershell
$env:DEEPSEEK_API_KEY="your-key"
.\.venv\Scripts\python.exe kernel\demo.py
```

## 边界

- 当前内核是单 Agent；三岗编排和岗位级 trace 尚未实现。
- 当前日志工具通过 SSH 执行 `docker logs`，尚未接入 Loki/Alloy。
- 当前 MCP 只暴露四个只读工具，知识检索尚未接入。
- `docker_restart` 会被审批闸门拦截，不会执行。
