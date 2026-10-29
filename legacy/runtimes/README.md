# legacy/runtimes

本目录保存**旧版运行时的历史实现**，仅作对照与存证用途，**不是当前主线**。

当前主线是 `kernel/`（自研 ReAct 内核）。这两个脚本不得用于新实验。

| 文件 | 形态 | 状态 |
|---|---|---|
| `aiops_agent.py` | 单 Agent MVP | 历史基线 |
| `aiops_multiagent.py` | 五岗 LangGraph 编排 | 历史基线 |

依赖见同目录 `requirements-legacy.txt`。

---

## 已知阻断（这些脚本现在跑不起来）

### 1. 硬编码已失效的运维主机

两个脚本都把 SSH 目标写死为常量 `SSH_HOST`，指向一台**已到期**的云主机。
在不修改源码的前提下，`docker_ps` / `read_logs` / `curl_endpoint` / `docker_restart`
四个工具全部失败，且失败信息会被当作工具输出继续传给模型。

### 2. `urllib.error` 未导入（真实缺陷）

两个脚本都只有：

```python
import urllib.request
```

却在 HTTP 错误分支里使用：

```python
except urllib.error.HTTPError as e:
```

`urllib.request` 不会把 `urllib.error` 绑定到 `urllib` 名字空间上，因此**一旦模型 API
返回非 2xx（鉴权失败、限流、5xx），错误处理路径本身会抛 `AttributeError`**，
而不是给出可读的 API 错误。

对照：`aiops_multiagent.py` 的 `query_prometheus` 更早的异常路径也受影响。

### 3. 不是 `urllib.request.quote` 的问题

早期文档曾把 `urllib.request.quote` 记为"用法错误"。**该结论不成立**：
它是 `urllib.parse.quote` 的再导出，在当前 Python 上工作正常。

```python
>>> import urllib.request
>>> urllib.request.quote("a b/c")
'a%20b/c'
```

真实缺陷是上面第 2 条的 `urllib.error` 未导入。此处更正，不再沿用旧说法。

### 4. 无依赖清单

仓库根目录此前没有 `requirements.txt` / `pyproject.toml` / `setup.py`，
`langgraph` 等依赖只存在于本机 `.venv`，干净克隆无法复现。
本目录的 `requirements-legacy.txt` 补齐了这份清单。

---

## 使用边界

- 可以作为论文中"单 Agent 基线"与"五岗编排"的**实现存证**引用。
- 不得作为可复现实验的入口——环境依赖已失效。
- 若确需重跑，须先解决上述 1、2 两条，并重新确定实验主机。
