# -*- coding: utf-8 -*-
"""
AIOps 毕设 · 多智能体故障诊断系统 —— 最小可运行原型（MVP）

功能：值班调度岗单 Agent，接收一条告警（如「/cart 返回 500」），
     自主调用 4 个工具完成「查指标 → 查容器 → 查日志 → 验证接口」的诊断链，
     最后给出根因结论与处置建议。

设计要点（对应开题报告）：
  1. 零第三方依赖 —— 只用 Python 标准库（urllib 调 API、subprocess 调 ssh）
  2. 工具层与 Agent 层分离 —— 后续扩展成 5 个岗位时，工具可复用
  3. 处置类工具（restart）带「人工审批」标记 —— Agent 只能提方案，不自动执行

使用方法：
  1. 确保本机已建立 SSH 隧道：ssh -L 3000:127.0.0.1:3000 -L 9090:127.0.0.1:9090 ubuntu@101.34.27.38
  2. 设置环境变量 DEEPSEEK_API_KEY（或直接填在下方 API_KEY）
  3. 运行：python aiops_agent.py
"""

import json
import os
import subprocess
import urllib.request

# ==================== 配置区 ====================

API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")   # 通过环境变量 DEEPSEEK_API_KEY 提供，勿写入代码
MODEL = "deepseek-chat"                            # DeepSeek 模型名
API_URL = "https://api.deepseek.com/chat/completions"

# 服务器连接信息（工具层通过 ssh 远程执行命令）
SSH_HOST = "ubuntu@101.34.27.38"

# 需要人工审批的操作（Agent 只能提方案，不能自动执行）
APPROVAL_REQUIRED = {"docker_restart", "docker_stop", "docker_start"}

# ==================== 工具层 ====================
# 每个工具：标准 Python 函数 + 一段给 LLM 看的描述（JSON Schema）
# 这是「工具调用接口」的雏形，未来多岗位共用这一层


def _ssh(cmd: str, timeout: int = 30) -> str:
    """通过 SSH 在服务器上执行命令，返回 stdout+stderr"""
    try:
        r = subprocess.run(
            ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", SSH_HOST, cmd],
            capture_output=True, text=True, timeout=timeout,
        )
        return (r.stdout + r.stderr).strip()
    except subprocess.TimeoutExpired:
        return "[错误] SSH 命令超时"
    except Exception as e:
        return f"[错误] SSH 执行失败: {e}"


def query_prometheus(query: str) -> str:
    """查询 Prometheus 指标（本机通过隧道访问 localhost:9090）。
    参数 query 为 PromQL，如 '100 - (avg(rate(node_cpu_seconds_total{mode=\"idle\"}[1m]))*100)'。
    返回 JSON 结果。"""
    url = "http://localhost:9090/api/v1/query?query=" + urllib.request.quote(query)
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.read().decode("utf-8")
    except Exception as e:
        return f"[错误] Prometheus 查询失败: {e}"


def docker_ps() -> str:
    """列出服务器上所有容器的名称与状态（对应 docker ps -a）。"""
    return _ssh('docker ps -a --format "{{.Names}}\\t{{.Status}}"')


def read_logs(container: str, tail: int = 30) -> str:
    """读取指定容器的最近日志。
    参数 container 为容器名（如 sockshop-carts-db-1），tail 为行数。"""
    return _ssh(f"docker logs --tail {tail} {container}")


def curl_endpoint(path: str) -> str:
    """请求一个 HTTP 接口并返回状态码（诊断「什么功能坏了」的入口）。
    参数 path 形如 '/cart'。"""
    return _ssh(f'curl -s -o /dev/null -w "%{{http_code}}" http://localhost{path}')


def docker_restart(container: str) -> str:
    """【需人工审批】重启指定容器。此操作会中断服务，Agent 不得自动执行。"""
    return _ssh(f"docker restart {container}")


# 工具注册表：LLM 看到的定义（function calling 用）
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "query_prometheus",
            "description": "查询 Prometheus 指标（CPU/内存等），参数为 PromQL 表达式",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "PromQL 表达式"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "docker_ps",
            "description": "列出所有容器及状态",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_logs",
            "description": "读取容器日志",
            "parameters": {
                "type": "object",
                "properties": {
                    "container": {"type": "string", "description": "容器名"},
                    "tail": {"type": "integer", "description": "行数，默认30"},
                },
                "required": ["container"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "curl_endpoint",
            "description": "请求 HTTP 接口返回状态码",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "接口路径，如 /cart"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "docker_restart",
            "description": "【需人工审批】重启容器，会中断服务",
            "parameters": {
                "type": "object",
                "properties": {"container": {"type": "string", "description": "容器名"}},
                "required": ["container"],
            },
        },
    },
]

# 工具名 -> 实际函数 的映射
TOOL_FUNCS = {
    "query_prometheus": query_prometheus,
    "docker_ps": docker_ps,
    "read_logs": read_logs,
    "curl_endpoint": curl_endpoint,
    "docker_restart": docker_restart,
}


# ==================== Agent 层（值班调度岗） ====================

SYSTEM_PROMPT = """你是 AIOps 值班调度岗，负责微服务系统的故障诊断。

你的职责：
1. 收到告警后，主动调用工具逐层排查，定位根因；
2. 诊断顺序参考：先确认症状（curl_endpoint），再查容器状态（docker_ps），
   再查日志（read_logs），必要时查指标（query_prometheus）；
3. 涉及「需人工审批」的操作（docker_restart），你只能给出建议方案，
   绝不能声称已经执行；
4. 最后用简洁中文输出：根因结论 + 证据链 + 处置建议。

注意：你正在诊断的是一套 Sock Shop 微服务（购物车 carts 依赖数据库 carts-db）。"""


def chat_with_tools(messages):
    """调用 DeepSeek API，支持 function calling 循环"""
    if not API_KEY:
        return "[错误] 未设置 DEEPSEEK_API_KEY。请在文件顶部填 key，或设置环境变量。"
    payload = {
        "model": MODEL,
        "messages": messages,
        "tools": TOOLS,
        "temperature": 0.2,
    }
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"error": f"API 调用失败 {e.code}: {e.read().decode('utf-8')}"}


def run_dispatch(alert: str):
    """值班调度岗主流程：处理一条告警"""
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"收到告警：{alert}，请诊断根因。"},
    ]

    for _ in range(8):  # 最多 8 轮工具调用，防止死循环
        resp = chat_with_tools(messages)
        if "error" in resp:
            print(resp["error"])
            return

        msg = resp["choices"][0]["message"]

        # 如果模型要求调用工具
        if msg.get("tool_calls"):
            messages.append(msg)  # 把 assistant 的工具调用请求放进历史
            for tc in msg["tool_calls"]:
                name = tc["function"]["name"]
                args = json.loads(tc["function"]["arguments"] or "{}")
                print(f"\n[工具调用] {name}({args})")

                if name in APPROVAL_REQUIRED:
                    # 处置类操作：不执行，只记录「已拦截，需人工审批」
                    result = f"[已拦截] 操作 {name} 需要人工审批，Agent 无权自动执行。请改为输出处置建议。"
                else:
                    result = TOOL_FUNCS[name](**args)

                print(f"[工具返回] {result[:200]}{'...' if len(result) > 200 else ''}")
                messages.append({
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": result,
                })
        else:
            # 模型给出最终结论
            return msg.get("content", "")

    return "[错误] 超过最大工具调用轮数，诊断未收敛"


if __name__ == "__main__":
    print("=" * 50)
    print("AIOps 值班调度岗 · MVP")
    print("前置：确保本机已开 SSH 隧道到服务器 3000/9090")
    print("=" * 50)

    if not API_KEY:
        print("\n⚠ 请先在文件顶部 API_KEY 处填入 DeepSeek Key，或设置环境变量 DEEPSEEK_API_KEY\n")
    else:
        # 示例告警：购物车接口故障（对应今天事件 B/C 的场景）
        alert = "用户反馈购物车打不开，接口 /cart 返回 500"
        print(f"\n告警：{alert}\n")
        print("开始诊断……\n")
        conclusion = run_dispatch(alert)
        print("\n" + "=" * 50)
        print("【诊断结论】")
        print(conclusion)
