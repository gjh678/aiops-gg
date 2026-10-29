# -*- coding: utf-8 -*-
"""
AIOps 毕设 · 多智能体故障诊断系统 —— 五岗位协作版（LangGraph 编排）

架构（对应开题报告「多智能体团队层」）：
  值班调度岗（入口，告警聚合）
    → 并行{ 日志分析岗 | 根因分析岗 }  取证
    → 处置执行岗（综合研判，人工审批）
    → 复盘归档岗（生成带证据链报告）

依赖：langgraph, langchain-core（已装在项目 .venv 中）
运行：.venv/Scripts/python aiops_multiagent.py

说明：本文件在 aiops_agent.py（单 Agent MVP）基础上扩展，
     工具层与单 Agent 版共用同一套逻辑（此处内联一份，保持单文件可读）。
"""

import json
import os
import subprocess
import urllib.request
from datetime import datetime

# LangGraph 相关导入
from langgraph.graph import StateGraph, END
from typing import TypedDict, Annotated
import operator

# ==================== 配置 ====================
API_KEY = os.environ.get("DEEPSEEK_API_KEY", "")   # 通过环境变量 DEEPSEEK_API_KEY 提供，勿写入代码
MODEL = "deepseek-chat"
API_URL = "https://api.deepseek.com/chat/completions"
SSH_HOST = "ubuntu@101.34.27.38"
APPROVAL_REQUIRED = {"docker_restart", "docker_stop", "docker_start"}


# ==================== 工具层（与单 Agent 版一致） ====================
def _ssh(cmd: str, timeout: int = 30) -> str:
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
    url = "http://localhost:9090/api/v1/query?query=" + urllib.request.quote(query)
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.read().decode("utf-8")
    except Exception as e:
        return f"[错误] Prometheus 查询失败: {e}"


def docker_ps() -> str:
    return _ssh('docker ps -a --format "{{.Names}}\\t{{.Status}}"')


def read_logs(container: str, tail: int = 30) -> str:
    return _ssh(f"docker logs --tail {tail} {container}")


def curl_endpoint(path: str) -> str:
    return _ssh(f'curl -s -o /dev/null -w "%{{http_code}}" http://localhost{path}')


def docker_restart(container: str) -> str:
    return _ssh(f"docker restart {container}")


TOOLS = [
    {"type": "function", "function": {
        "name": "query_prometheus",
        "description": "查询 Prometheus 指标（CPU/内存等），参数为 PromQL",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string", "description": "PromQL 表达式"}}, "required": ["query"]}}},
    {"type": "function", "function": {
        "name": "docker_ps",
        "description": "列出所有容器及状态",
        "parameters": {"type": "object", "properties": {}}}},
    {"type": "function", "function": {
        "name": "read_logs",
        "description": "读取容器日志",
        "parameters": {"type": "object", "properties": {
            "container": {"type": "string", "description": "容器名"},
            "tail": {"type": "integer", "description": "行数，默认30"}}, "required": ["container"]}}},
    {"type": "function", "function": {
        "name": "curl_endpoint",
        "description": "请求 HTTP 接口返回状态码",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string", "description": "接口路径，如 /cart"}}, "required": ["path"]}}},
    {"type": "function", "function": {
        "name": "docker_restart",
        "description": "【需人工审批】重启容器，会中断服务",
        "parameters": {"type": "object", "properties": {
            "container": {"type": "string", "description": "容器名"}}, "required": ["container"]}}},
]

TOOL_FUNCS = {
    "query_prometheus": query_prometheus,
    "docker_ps": docker_ps,
    "read_logs": read_logs,
    "curl_endpoint": curl_endpoint,
    "docker_restart": docker_restart,
}


def _evidence(by: str, summary: str, source: str = "n/a", raw: str = "") -> dict:
    """构造一条结构化证据，字段与 ops/tickets/*/ticket.json 的 evidence 元素对齐。

    source 约定：取证岗填实际执行的命令；非取证岗填 "n/a"。
    """
    return {
        "by": by,
        "at": datetime.now().astimezone().isoformat(),
        "source": source,
        "raw": raw,
        "summary": summary,
    }


def _call_llm(messages, with_tools: bool = True):
    """调用 DeepSeek，支持工具调用（单轮，不做循环，循环由各岗位自己处理）。

    with_tools=False 用于不持工具的岗位（调度/处置/复盘）——不把工具清单发给模型，
    使其在结构上无法请求任何工具，与 Claude Code 版对应岗位的权限结构对齐。
    """
    if not API_KEY:
        return {"error": "未设置 DEEPSEEK_API_KEY"}
    payload = {"model": MODEL, "messages": messages, "temperature": 0.2}
    if with_tools:
        payload["tools"] = TOOLS
    req = urllib.request.Request(
        API_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {API_KEY}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return {"error": f"API {e.code}: {e.read().decode('utf-8')}"}


def _run_tool_loop(messages, max_rounds=6):
    """通用工具调用循环：让某个岗位反复调用工具直到给出结论。

    返回 {"text": 结论文本, "sources": 执行过的工具调用, "raw": 合并的原始工具输出}，
    sources/raw 用于填充结构化 evidence。
    """
    sources, raws = [], []
    for _ in range(max_rounds):
        resp = _call_llm(messages)
        if "error" in resp:
            return {"text": resp["error"], "sources": sources, "raw": "\n\n".join(raws)}
        msg = resp["choices"][0]["message"]
        if msg.get("tool_calls"):
            messages.append(msg)
            for tc in msg["tool_calls"]:
                name = tc["function"]["name"]
                args = json.loads(tc["function"]["arguments"] or "{}")
                call_repr = f"{name}({json.dumps(args, ensure_ascii=False)})"
                sources.append(call_repr)
                if name in APPROVAL_REQUIRED:
                    result = f"[已拦截] {name} 需人工审批，禁止自动执行"
                else:
                    result = TOOL_FUNCS[name](**args)
                raws.append(f"$ {call_repr}\n{result}")
                messages.append({"role": "tool", "tool_call_id": tc["id"], "content": result})
        else:
            return {"text": msg.get("content", ""), "sources": sources, "raw": "\n\n".join(raws)}
    return {"text": "[错误] 工具调用未收敛", "sources": sources, "raw": "\n\n".join(raws)}


# ==================== State 定义 ====================
class TeamState(TypedDict):
    alert: str                                    # 原始告警
    evidence: Annotated[list, operator.add]       # 各岗位产出的证据（自动累加）
    log_findings: str                             # 日志岗结论
    rca_findings: str                             # 根因岗结论
    action_plan: str                              # 处置岗方案
    final_report: str                             # 复盘岗报告


# ==================== 五个岗位节点 ====================

# ① 值班调度岗：入口，理解告警并决定排查方向
def dispatcher(state: TeamState) -> dict:
    prompt = (
        "你是值班调度岗。收到一条告警，请判断故障类型、涉及哪些服务、应重点排查什么。"
        "用简洁中文输出，并把结论作为排查指令传给下游。"
    )
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": f"告警：{state['alert']}"},
    ]
    # 调度岗不调用工具，纯分析派单
    resp = _call_llm(messages, with_tools=False)
    if "error" in resp:
        return {"evidence": [_evidence("duty-dispatcher", resp["error"])]}
    content = resp["choices"][0]["message"]["content"]
    return {"evidence": [_evidence("duty-dispatcher", content)]}


# ② 日志分析岗：读日志取证
def log_analyst(state: TeamState) -> dict:
    prompt = (
        "你是日志分析岗。根据告警和调度指令，调用 read_logs 工具读取相关容器日志，"
        "找出异常（错误、连接失败、重启、OOM 等）。全程中文输出。"
    )
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": f"告警：{state['alert']}\n调度指令：{state['evidence'][-1]['summary'] if state['evidence'] else '无'}"},
    ]
    r = _run_tool_loop(messages)
    return {
        "log_findings": r["text"],
        "evidence": [_evidence("log-analyst", r["text"], source="; ".join(r["sources"]) or "n/a", raw=r["raw"])],
    }


# ③ 根因分析岗：查容器状态 + 指标
def rca_analyst(state: TeamState) -> dict:
    prompt = (
        "你是根因分析岗。根据告警，调用 docker_ps 查容器状态、query_prometheus 查指标，"
        "推断根因。全程中文输出。"
    )
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": f"告警：{state['alert']}"},
    ]
    r = _run_tool_loop(messages)
    return {
        "rca_findings": r["text"],
        "evidence": [_evidence("rca-analyst", r["text"], source="; ".join(r["sources"]) or "n/a", raw=r["raw"])],
    }


# ④ 处置执行岗：综合证据，出方案（人工审批）
# 结构对齐：本岗不持工具、不自行取证（取证是日志岗/根因岗职责），
# 与 Claude Code 版 action-executor「无 Bash」的权限结构对称。
def executor(state: TeamState) -> dict:
    prompt = (
        "你是处置执行岗。综合日志岗和根因岗的证据，给出处置方案。"
        "注意：涉及 docker_restart 等操作必须标注【需人工审批】，不得声称已执行。"
        "若服务已自愈，明确说明无需操作。全程中文输出。"
    )
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": (
            f"告警：{state['alert']}\n"
            f"日志岗结论：{state.get('log_findings', '无')}\n"
            f"根因岗结论：{state.get('rca_findings', '无')}"
        )},
    ]
    resp = _call_llm(messages, with_tools=False)
    if "error" in resp:
        return {"action_plan": f"[处置岗失败] {resp['error']}"}
    content = resp["choices"][0]["message"]["content"]
    return {"action_plan": content}


# ⑤ 复盘归档岗：生成最终报告
def archivist(state: TeamState) -> dict:
    prompt = (
        "你是复盘归档岗。请基于完整证据链，生成一份结构化的故障复盘报告，包含："
        "①故障概述 ②根因 ③证据链 ④处置动作 ⑤改进建议。"
        "这份报告将写入处置知识库，用于后续相似故障的召回。全程中文输出。"
    )
    messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": (
            f"告警：{state['alert']}\n\n"
            f"【日志岗结论】\n{state.get('log_findings', '无')}\n\n"
            f"【根因岗结论】\n{state.get('rca_findings', '无')}\n\n"
            f"【处置执行岗方案】\n{state.get('action_plan', '无')}\n\n"
            f"【证据链】\n"
            + "\n".join(f"[{e['by']}] {e['summary']}" for e in state.get("evidence", []))
        )},
    ]
    resp = _call_llm(messages, with_tools=False)
    if "error" in resp:
        return {"final_report": f"[复盘失败] {resp['error']}"}
    content = resp["choices"][0]["message"]["content"]
    return {"final_report": content}


# ==================== 组装 LangGraph ====================
def build_graph():
    g = StateGraph(TeamState)

    g.add_node("dispatcher", dispatcher)
    g.add_node("log_analyst", log_analyst)
    g.add_node("rca_analyst", rca_analyst)
    g.add_node("executor", executor)
    g.add_node("archivist", archivist)

    g.set_entry_point("dispatcher")
    # 调度岗之后，日志岗与根因岗并行取证
    g.add_edge("dispatcher", "log_analyst")
    g.add_edge("dispatcher", "rca_analyst")
    # 两个取证岗都完成后，进入处置岗（LangGraph 会自动等待并行分支汇合）
    g.add_edge("log_analyst", "executor")
    g.add_edge("rca_analyst", "executor")
    # 处置岗 → 复盘岗 → 结束
    g.add_edge("executor", "archivist")
    g.add_edge("archivist", END)

    return g.compile()


def run_team(alert: str):
    graph = build_graph()
    result = graph.invoke({"alert": alert, "evidence": []})
    return result


if __name__ == "__main__":
    print("=" * 60)
    print("AIOps 五岗位多智能体协作 · LangGraph 版")
    print("前置：本机 SSH 隧道 + 服务器容器运行中")
    print("=" * 60)

    if not API_KEY:
        print("\n⚠ 请先在文件顶部 API_KEY 填 DeepSeek Key\n")
    else:
        alert = "用户反馈购物车打不开，接口 /cart 返回 500"
        print(f"\n告警：{alert}\n")
        print("五岗位开始协作……\n")

        result = run_team(alert)

        print("\n" + "=" * 60)
        print("【最终复盘报告】")
        print(result.get("final_report", "[无报告]"))
        print("\n" + "=" * 60)
        print(f"证据链共 {len(result.get('evidence', []))} 条")
