# 模型切换与成本可观测

## 1. 页面显示

工作台顶部显示当前模型，例如：

```text
模型 qwen-plus
```

控制条显示：

```text
模型：qwen-plus
今日：12,345 tokens / $0.0123
预算：单次 $0.10 / 日 $1.00
```

点击“今日”可打开近 7 天成本抽屉，按模型、岗位汇总。金额是按本地价格表**估算**，不是厂商账单。

## 2. 换 Key：只换 Key

在服务器执行：

```bash
ssh -t root@47.99.2.222 "bash /root/aiops/scripts/set_llm_key.sh"
```

脚本会：

1. 备份 `.env`；
2. 隐藏输入两次 Key；
3. 按当前 `LLM_PROVIDER` 写入对应变量（qwen → `QWEN_API_KEY`，deepseek → `DEEPSEEK_API_KEY`）；
4. `chmod 600`；
5. 重启 `aiops-platform`；
6. 检查 `/health` 和 `/version`，失败自动回滚。

预计 1 分钟。

## 3. 换厂商：顺序 / 内容 / 时间

| 顺序 | 内容 | 时间 |
|---|---|---|
| 1 | 在服务器执行 `set_llm_key.sh --provider qwen|deepseek|moonshot|openai`，写入新 Key | 1 分钟 |
| 2 | 刷新工作台，进入「系统设置 → 模型与成本」 | 5 秒 |
| 3 | 选择目标档位，点「测试并切换」；平台先做 basic/JSON/工具三项探测 | 10–30 秒 |
| 4 | 切换成功后跑一条短诊断，确认链路正常 | 30–90 秒 |

换厂商示例：

```bash
ssh -t root@47.99.2.222 "bash /root/aiops/scripts/set_llm_key.sh --provider deepseek"
```

脚本会写 `DEEPSEEK_API_KEY`，并更新 `LLM_PROVIDER / LLM_MODEL / LLM_BASE_URL`。多档位切换时，建议每个 provider 用独立 Key，不要把同一个 Key 填到多个变量。

## 4. 切换前探测

`POST /api/system/llm/probe`：

- `basic`：最小连通性请求；
- `json`：要求模型输出可解析 JSON；
- `tools`：要求模型返回 `tool_calls`（三岗诊断必需）。

全部通过才允许切换。失败时显示：

| 错误码 | 含义 | 处理 |
|---|---|---|
| `quota_exhausted` | Key 额度不足（402 / insufficient_quota） | 充值、换 Key 或换档位 |
| `auth_failed` | Key 无效/失效 | 服务端更新 Key |
| `permission_denied` | Key 无权限访问该模型 | 换 Key 或换档位 |
| `rate_limited` | 限流（429） | 稍后重试 |
| `platform_budget_exceeded` | 平台预算闸门 | 调整预算或换低价模型 |
| `context_length_exceeded` | 上下文超限 | 缩短输入或换长上下文模型 |
| `upstream_timeout` | 模型服务超时/不可达 | 稍后重试 |

## 5. 安全边界

- 前端**不接收、不显示、不存储** API Key；
- Key 只在服务端 `.env` 或权限 600 的密钥文件中；
- 切换接口只接收 `profile_id`，不接收 `base_url` 或 Key；
- 前端只显示 `key_configured: true/false`；
- 不在 URL、localStorage、日志、截图中放 Key；
- 公司统一采购的 Key 不要私自切换到外部 provider，先确认合规。

## 6. 接口

```text
GET  /api/system/llm
GET  /api/system/llm/profiles
GET  /api/system/llm/catalog?refresh=true
POST /api/system/llm/probe
POST /api/system/llm/switch
GET  /api/cost/summary?range=today|7d|30d|all
```

`/api/system/llm` 返回当前模型、预算、今日 token/费用和最近探测状态，不返回任何密钥。

## 7. 页面入口

左侧主菜单新增两个一级入口：

- **模型**：按 provider 展示从 `/models` 动态发现的模型；Key 未配置的 provider 只能看预置档位，不能切换；点「测试并切换」会先跑 basic / JSON / 工具探测。
- **成本**：支持今天 / 近 7 天 / 近 30 天 / 全部；显示调用次数、输入/输出 token、估算成本、按模型堆叠条和按岗位表格。

模型发现结果缓存 5 分钟；页面「刷新模型列表」会强制刷新。发现接口失败时保留 curated 预置档位作为 fallback。
