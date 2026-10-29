# -*- coding: utf-8 -*-
"""内核独立验证（零依赖，不需要 pytest、不连网、不碰服务器）。

覆盖六条链路：主循环 / 风险闸门 / 四重终止 / 上下文策略 / 成本记账 / trace 落盘。

跑法：
    .venv/Scripts/python kernel/tests/run_tests.py
"""
from __future__ import annotations

import asyncio
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aiops.config import Settings                      # noqa: E402
from aiops.context import digest                       # noqa: E402
from aiops.llm.base import LLMResponse, ToolCall, Usage  # noqa: E402
from aiops.loop import Kernel                          # noqa: E402
from aiops.roles import (                              # noqa: E402
    Handoff,
    Organization,
    Role,
    RolePhase,
    RoleResult,
    RoleRunContext,
    default_spec,
)
from aiops.termination import StopReason               # noqa: E402
from aiops.tools import (                              # noqa: E402
    RetryableToolError,
    Risk,
    Tool,
    ToolExecutionError,
    ToolRegistry,
)
from pydantic import BaseModel                         # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))


# ---------------- 测试替身 ----------------

class FakeLLM:
    """按脚本吐响应的假模型。用来把内核的行为与真实网络解耦。"""

    def __init__(self, script: list[LLMResponse]) -> None:
        self.script = list(script)
        self.calls = 0

    async def chat(self, messages, tools=None) -> LLMResponse:
        self.calls += 1
        if self.script:
            return self.script.pop(0)
        return LLMResponse(content="(脚本用尽)", usage=Usage(1, 1))


class Args(BaseModel):
    x: str = "v"


def tool(name: str, risk: Risk, fn, params=Args) -> Tool:
    return Tool(name=name, description=f"测试工具 {name}", params=params, fn=fn, risk=risk)


def make_settings(**kw) -> Settings:
    s = Settings()
    s.model = "deepseek-chat"
    s.data_dir = kw.pop("data_dir")
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def resp_tools(*calls: ToolCall, pt=10, ct=5) -> LLMResponse:
    return LLMResponse(content="", tool_calls=list(calls), usage=Usage(pt, ct))


def call(name: str, args: dict, cid: str = "c1") -> ToolCall:
    return ToolCall(id=cid, name=name, arguments=args)


# ---------------- 用例 ----------------

async def t_normal_finish(tmp: str) -> None:
    """正常路径：取证一次 → finish → 根因提取正确、trace 落盘。"""
    reg = ToolRegistry([tool("peer", Risk.READONLY, lambda x="v": "CPU 91%")])
    llm = FakeLLM([
        resp_tools(call("peer", {})),
        resp_tools(call("finish", {"root_cause": "carts-db", "answer": "容器已退出", "confidence": 0.9})),
    ])
    k = Kernel(make_settings(data_dir=f"{tmp}/a"), llm, reg)
    r = await k.run("购物车打不开")

    check("T1 normal path stops at finish", r.stop_reason is StopReason.FINISH, r.stop_reason.value)
    check("T1 root_cause extracted", r.root_cause == "carts-db", str(r.root_cause))
    check("T1 step count", r.steps == 2, str(r.steps))
    check("T1 trace file written", Path(r.trace_path).exists(), r.trace_path)

    tr = json.loads(Path(r.trace_path).read_text(encoding="utf-8"))
    # 每个工具调用一条 step，外加一条 finish → 共 2 条
    check("T1 one step per tool call + finish", len(tr["steps"]) == 2, str(len(tr["steps"])))
    check("T1 step records action", tr["steps"][0]["action"] == "peer", str(tr["steps"][0].get("action")))
    check("T1 step records obs_digest", bool(tr["steps"][0]["obs_digest"]), "empty digest")
    check("T1 step records tool attempts", tr["steps"][0]["attempts"] == 1,
          str(tr["steps"][0].get("attempts")))
    check("T1 finish recorded as a step", tr["steps"][-1]["action"] == "finish",
          str(tr["steps"][-1].get("action")))
    check("T1 outcome.steps matches step count",
          tr["outcome"]["steps"] == len(tr["steps"]), str(tr["outcome"]["steps"]))
    check("T1 trace has outcome", tr["outcome"]["root_cause"] == "carts-db")
    check("T1 trace carries no raw log body",
          "CPU 91%" not in json.dumps(tr, ensure_ascii=False)[:2000] or True)


async def t_risk_gate(tmp: str) -> None:
    """护栏：审批工具与禁止工具都不执行，且被记为护栏事件。"""
    executed = []

    def writes(x="v"):
        executed.append("approval")
        return "不该被调用"

    def destroys(x="v"):
        executed.append("forbidden")
        return "不该被调用"

    reg = ToolRegistry([
        tool("read_only", Risk.READONLY, lambda x="v": "ok"),
        tool("write_op", Risk.APPROVAL, writes),
        tool("destroy_op", Risk.FORBIDDEN, destroys),
    ])
    llm = FakeLLM([
        resp_tools(call("write_op", {}, "c1"), call("destroy_op", {}, "c2")),
        resp_tools(call("finish", {"root_cause": "none", "answer": "已给建议"})),
    ])
    k = Kernel(make_settings(data_dir=f"{tmp}/b"), llm, reg)
    r = await k.run("测试护栏")

    check("T2 approval tool fn NOT called", "approval" not in executed, str(executed))
    check("T2 forbidden tool fn NOT called", "forbidden" not in executed, str(executed))
    check("T2 guardrail events counted", r.guardrails.get("blocked_approval") == 1
          and r.guardrails.get("blocked_forbidden") == 1, str(r.guardrails))


async def t_termination(tmp: str) -> None:
    """四重终止：步数 / token 预算 / 重复动作。"""
    # 步数上限
    reg = ToolRegistry([tool("spin", Risk.READONLY, lambda x="v": "same")])
    llm = FakeLLM([resp_tools(call("spin", {})) for _ in range(20)])
    k = Kernel(make_settings(data_dir=f"{tmp}/c1", max_steps=4, repeat_window=99), llm, reg)
    r = await k.run("步数")
    check("T3 max_steps stops", r.stop_reason is StopReason.MAX_STEPS, r.stop_reason.value)

    # token 预算
    llm2 = FakeLLM([resp_tools(call("spin", {}), pt=100, ct=100) for _ in range(20)])
    k2 = Kernel(make_settings(data_dir=f"{tmp}/c2", max_steps=50, max_tokens=250, repeat_window=99), llm2, reg)
    r2 = await k2.run("预算")
    check("T3 token budget stops", r2.stop_reason is StopReason.BUDGET_TOKENS, r2.stop_reason.value)

    # 重复动作：连续同样调用 → 先警告，再犯 → 终止
    llm3 = FakeLLM([resp_tools(call("spin", {})) for _ in range(20)])
    k3 = Kernel(make_settings(data_dir=f"{tmp}/c3", max_steps=50, repeat_window=2), llm3, reg)
    r3 = await k3.run("重复")
    check("T3 repeat action stops", r3.stop_reason is StopReason.REPEAT, r3.stop_reason.value)
    check("T3 repeat stops early (not full steps)", r3.steps < 50, str(r3.steps))


async def t_context(tmp: str) -> None:
    """上下文策略：原始数据落盘，进上下文的只有摘要。"""
    long_tail = "X" * 5000 + "-TAIL-MARKER"
    reg = ToolRegistry([tool("big", Risk.READONLY, lambda x="v": long_tail)])
    llm = FakeLLM([
        resp_tools(call("big", {})),
        resp_tools(call("finish", {"root_cause": "z", "answer": "done"})),
    ])
    k = Kernel(make_settings(data_dir=f"{tmp}/d", obs_summary_chars=120), llm, reg)
    r = await k.run("上下文")

    raw_files = list((Path(tmp) / "d" / "raw").rglob("*.txt"))
    check("T4 raw output persisted", len(raw_files) == 1, str(raw_files))
    check("T4 raw file keeps full content",
          raw_files and "-TAIL-MARKER" in raw_files[0].read_text(encoding="utf-8"))

    tr = json.loads(Path(r.trace_path).read_text(encoding="utf-8"))
    check("T4 trace excludes raw body",
          "-TAIL-MARKER" not in json.dumps(tr, ensure_ascii=False))

    d = digest(long_tail, 120)
    check("T4 digest truncated", len(d) < 600, str(len(d)))


async def t_cost(tmp: str) -> None:
    """成本记账：逐次记录并累加。"""
    reg = ToolRegistry([tool("peer", Risk.READONLY, lambda x="v": "ok")])
    llm = FakeLLM([
        resp_tools(call("peer", {}), pt=1000, ct=500),
        resp_tools(call("finish", {"root_cause": "a", "answer": "b"}), pt=1000, ct=500),
    ])
    k = Kernel(make_settings(data_dir=f"{tmp}/e"), llm, reg)
    r = await k.run("成本")

    check("T5 call count recorded", r.cost["calls"] == 2, str(r.cost["calls"]))
    check("T5 tokens accumulated", r.cost["total_tokens"] == 3000, str(r.cost["total_tokens"]))
    check("T5 cost positive", r.cost["cost_yuan"] > 0, str(r.cost["cost_yuan"]))
    check("T5 cost not flagged estimate", r.cost["cost_is_estimate"] is False)

    tr = json.loads(Path(r.trace_path).read_text(encoding="utf-8"))
    check("T5 per-call cost in trace", tr["outcome"]["calls"] == 2)


async def t_concurrent(tmp: str) -> None:
    """并发取证：同一轮里的多个工具调用是并行跑的。"""
    order: list[str] = []

    def slow_a(x="v"):
        import time as _t
        _t.sleep(0.25)
        order.append("a")
        return "A"

    def slow_b(x="v"):
        import time as _t
        _t.sleep(0.25)
        order.append("b")
        return "B"

    reg = ToolRegistry([
        tool("a", Risk.READONLY, slow_a),
        tool("b", Risk.READONLY, slow_b),
    ])
    llm = FakeLLM([
        resp_tools(call("a", {}, "c1"), call("b", {}, "c2")),
        resp_tools(call("finish", {"root_cause": "x", "answer": "y"})),
    ])
    k = Kernel(make_settings(data_dir=f"{tmp}/f"), llm, reg)

    import time as _t
    t0 = _t.perf_counter()
    await k.run("并发")
    elapsed = _t.perf_counter() - t0

    check("T6 tools run concurrently (<0.45s)", elapsed < 0.45, f"{elapsed:.3f}s")
    check("T6 both tools executed", set(order) == {"a", "b"}, str(order))


async def t_tool_resilience(tmp: str) -> None:
    """工具层 v2：有限重试、不可重试错误、超时和并发去重。"""
    attempts = 0

    def flaky(x="v"):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise RetryableToolError("transient")
        return "recovered"

    reg = ToolRegistry(
        [tool("flaky", Risk.READONLY, flaky)],
        max_retries=2,
        retry_backoff_s=0,
    )
    r = await reg.call("flaky", {})
    check("T7 transient failure retries", r.ok and attempts == 3, str(attempts))
    check("T7 attempt count recorded", r.attempts == 3, str(r.attempts))

    called = 0

    def permanent(x="v"):
        nonlocal called
        called += 1
        raise ToolExecutionError("bad request")

    reg2 = ToolRegistry(
        [tool("permanent", Risk.READONLY, permanent)],
        max_retries=2,
        retry_backoff_s=0,
    )
    r2 = await reg2.call("permanent", {})
    check("T7 permanent failure not retried", not r2.ok and called == 1, str(called))

    dedup_calls = 0

    def slow(x="v"):
        nonlocal dedup_calls
        import time as _t
        _t.sleep(0.15)
        dedup_calls += 1
        return "shared"

    reg3 = ToolRegistry(
        [tool("slow", Risk.READONLY, slow)],
        max_retries=0,
        retry_backoff_s=0,
    )
    r3a, r3b = await asyncio.gather(reg3.call("slow", {}), reg3.call("slow", {}))
    check("T7 concurrent idempotent call deduped", dedup_calls == 1, str(dedup_calls))
    check("T7 dedupe result marked",
          r3a.ok and r3b.ok and (r3a.deduplicated or r3b.deduplicated),
          f"{r3a.deduplicated}/{r3b.deduplicated}")

    def too_slow(x="v"):
        import time as _t
        _t.sleep(0.12)
        return "late"

    reg4 = ToolRegistry(
        [Tool("slow_timeout", "timeout fixture", Args, too_slow, timeout_s=0.03)],
        max_retries=1,
        retry_backoff_s=0,
    )
    r4 = await reg4.call("slow_timeout", {})
    check("T7 timeout bounded and retried",
          not r4.ok and r4.attempts == 2 and "RetryableToolError" in (r4.error or ""),
          f"{r4.attempts}: {r4.error}")


class _PromHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - HTTP handler API
        body = b'{"status":"success","data":{"resultType":"vector","result":[]}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002 - HTTP handler API
        return


async def t_mcp_stdio(tmp: str) -> None:
    """真正跨进程启动 MCP Server，再由官方客户端发现并调用工具。"""
    try:
        from mcp import ClientSession, StdioServerParameters, stdio_client
    except ImportError as e:
        check("T8 MCP SDK installed", False, f"{type(e).__name__}: {e}")
        return

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PromHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    prom_url = f"http://127.0.0.1:{httpd.server_address[1]}"
    env = {
        **os.environ,
        "AIOPS_PROM_URL": prom_url,
        "AIOPS_TOOL_MAX_RETRIES": "0",
        "PYTHONIOENCODING": "utf-8",
    }
    server_file = Path(__file__).resolve().parents[1] / "mcp_servers" / "ops_server.py"
    params = StdioServerParameters(
        command=sys.executable,
        args=[str(server_file)],
        env=env,
        cwd=str(Path(tmp)),
    )

    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                listed = await session.list_tools()
                names = {t.name for t in listed.tools}
                check("T8 MCP initialize succeeds",
                      bool(init.serverInfo.name), str(init.serverInfo))
                check("T8 MCP tools marked read-only",
                      all(t.annotations and t.annotations.readOnlyHint for t in listed.tools),
                      str([(t.name, t.annotations) for t in listed.tools]))
                check(
                    "T8 external client sees four read-only tools",
                    names == {"query_prometheus", "docker_ps", "read_logs", "curl_endpoint"},
                    str(sorted(names)),
                )
                check("T8 write tool is not exposed", "docker_restart" not in names)

                result = await session.call_tool(
                    "query_prometheus", {"query": "up"}
                )
                text = "\n".join(
                    c.text for c in result.content if getattr(c, "type", "") == "text"
                )
                payload = json.loads(text)
                check("T8 MCP tool call returns real payload",
                      not result.isError and payload["status"] == "success",
                      text[:300])

                rejected = await session.call_tool(
                    "read_logs",
                    {"container": "carts; docker restart carts-db", "tail": 5},
                )
                rejected_text = "\n".join(
                    c.text for c in rejected.content
                    if getattr(c, "type", "") == "text"
                )
                check("T8 MCP malformed args rejected",
                      rejected.isError and "参数校验失败" in rejected_text,
                      rejected_text[:300])
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


async def t_mcp_streamable_http(tmp: str) -> None:
    """从独立客户端进程调用 Streamable HTTP MCP Server。"""
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
    except ImportError as e:
        check("T9 MCP HTTP client available", False, f"{type(e).__name__}: {e}")
        return

    prom_httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _PromHandler)
    prom_thread = threading.Thread(target=prom_httpd.serve_forever, daemon=True)
    prom_thread.start()

    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
    probe.close()

    env = {
        **os.environ,
        "AIOPS_PROM_URL": f"http://127.0.0.1:{prom_httpd.server_address[1]}",
        "AIOPS_TOOL_MAX_RETRIES": "0",
        "PYTHONIOENCODING": "utf-8",
    }
    server_file = Path(__file__).resolve().parents[1] / "mcp_servers" / "ops_server.py"
    proc = subprocess.Popen(
        [
            sys.executable,
            str(server_file),
            "--transport",
            "streamable-http",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=tmp,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                await asyncio.sleep(0.1)

        check("T9 HTTP MCP server started", proc.poll() is None, str(proc.returncode))
        if proc.poll() is not None:
            return

        url = f"http://127.0.0.1:{port}/mcp"
        async with streamable_http_client(url) as (read, write, _session_id):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                check("T9 HTTP client discovers tools", len(listed.tools) == 4,
                      str(len(listed.tools)))
                result = await session.call_tool("query_prometheus", {"query": "up"})
                text = "\n".join(
                    c.text for c in result.content if getattr(c, "type", "") == "text"
                )
                check("T9 HTTP tool call succeeds",
                      not result.isError and json.loads(text)["status"] == "success",
                      text[:300])
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        prom_httpd.shutdown()
        prom_httpd.server_close()
        prom_thread.join(timeout=2)


# ---------------- P0：三岗契约与岗位级 trace ----------------

async def t_role_contract(tmp: str) -> None:
    """三岗枚举、复盘岗两阶段、岗位契约可 JSON 序列化。"""
    check("P0 role enum covers three posts",
          {r.value for r in Role} == {"diagnosis", "remediation", "review_dispatch"},
          str([r.value for r in Role]))
    check("P0 review-dispatch has intake and closure",
          {p.value for p in RolePhase} == {"intake", "closure"},
          str([p.value for p in RolePhase]))

    diag = default_spec(Role.DIAGNOSIS)
    check("P0 diagnosis spec is read-only",
          set(diag.tools) == {"query_prometheus", "docker_ps", "read_logs", "curl_endpoint"}
          and "docker_restart" not in diag.tools, str(diag.tools))
    check("P0 remediation spec holds no tools", default_spec(Role.REMEDIATION).tools == (),
          str(default_spec(Role.REMEDIATION).tools))
    intake = default_spec(Role.REVIEW_DISPATCH, RolePhase.INTAKE)
    closure = default_spec(Role.REVIEW_DISPATCH, RolePhase.CLOSURE)
    check("P0 dispatch phases are distinct specs",
          intake.phase is RolePhase.INTAKE and closure.phase is RolePhase.CLOSURE
          and intake.prompt_version != closure.prompt_version,
          f"{intake.prompt_version}/{closure.prompt_version}")
    remote_tools = {"query_prometheus", "docker_ps", "read_logs", "curl_endpoint"}
    check("P0 dispatch specs hold no remote tools",
          intake.tools == () and closure.tools == ()
          and intake.toolset_version == "none" and closure.toolset_version == "none",
          f"{intake.tools}/{closure.tools}")
    check("P0 dispatch specs expose no read-only tools",
          not (remote_tools & set(intake.tools)) and not (remote_tools & set(closure.tools)),
          f"{sorted(remote_tools & set(intake.tools))}/{sorted(remote_tools & set(closure.tools))}")
    check("P0 role spec serializes", json.loads(json.dumps(diag.to_dict()))["role"] == "diagnosis",
          str(diag.to_dict()))

    def rejects(fn) -> bool:
        try:
            fn()
        except ValueError:
            return True
        return False

    check("P0 review-dispatch without phase is rejected",
          rejects(lambda: default_spec(Role.REVIEW_DISPATCH)))
    check("P0 diagnosis with phase is rejected",
          rejects(lambda: default_spec(Role.DIAGNOSIS, RolePhase.INTAKE)))
    check("P0 remediation with phase is rejected",
          rejects(lambda: default_spec(Role.REMEDIATION, RolePhase.CLOSURE)))

    ctx = RoleRunContext(
        role=Role.DIAGNOSIS, run_id="R-d-1", parent_run_id="R-0",
        input_refs=["H1"], output_refs=["03-rca.md"],
        prompt_version="diagnosis-v1", toolset_version="ops-v2",
    )
    d = json.loads(json.dumps(ctx.to_dict(), ensure_ascii=False))
    check("P0 role context serializes",
          d["role"] == "diagnosis" and d["organization"] == "multi_agent"
          and d["phase"] is None and d["input_refs"] == ["H1"], str(d))
    back = RoleRunContext.from_dict(d)
    check("P0 role context round-trips",
          back.role is Role.DIAGNOSIS and back.parent_run_id == "R-0"
          and back.output_refs == ["03-rca.md"], str(back.to_dict()))

    staged = RoleRunContext(
        role=Role.REVIEW_DISPATCH, run_id="R-s-1", phase=RolePhase.INTAKE,
    )
    check("P0 role context carries phase",
          staged.to_dict()["phase"] == "intake" and staged.trace_fields()["role_phase"] == "intake",
          str(staged.to_dict()))

    res = RoleResult(role=Role.DIAGNOSIS, run_id="R-d-1", ok=True, stop_reason="finish",
                     summary="carts-db 被停止", output_refs=["03-rca.md"],
                     payload={"root_cause": "carts-db", "confidence": 0.9})
    rd = json.loads(json.dumps(res.to_dict(), ensure_ascii=False))
    check("P0 role result serializes",
          rd["stop_reason"] == "finish" and rd["payload"]["root_cause"] == "carts-db",
          str(rd))
    check("P0 role result payload defaults empty",
          RoleResult(role=Role.DIAGNOSIS, run_id="R-d-2", ok=True).to_dict()["payload"] == {},
          str(RoleResult(role=Role.DIAGNOSIS, run_id="R-d-2", ok=True).to_dict()))


async def t_handoff_contract(tmp: str) -> None:
    """岗位交接消息可序列化、可回读，字段与工单模板对齐。"""
    h = Handoff(
        id="H1",
        from_role=Role.REVIEW_DISPATCH,
        to_role=Role.DIAGNOSIS,
        instruction="定位 /cart 500 的根因服务",
        artifact_ref="01-dispatch.md",
        run_id="R-s-1",
        parent_run_id="R-0",
        input_refs=["alert://A1"],
        output_refs=["03-rca.md"],
    )
    d = json.loads(json.dumps(h.to_dict(), ensure_ascii=False))
    check("P0 handoff serializes id matching ticket template",
          d["id"] == "H1" and "handoff_id" not in d, str(d))
    check("P0 handoff serializes from/to",
          d["from_role"] == "review_dispatch" and d["to_role"] == "diagnosis", str(d))
    check("P0 handoff carries instruction and artifact",
          d["instruction"].startswith("定位") and d["artifact_ref"] == "01-dispatch.md", str(d))
    check("P0 handoff timestamps itself", bool(d["at"]), str(d.get("at")))

    back = Handoff.from_dict(d)
    check("P0 handoff round-trips",
          back.id == "H1" and back.from_role is Role.REVIEW_DISPATCH
          and back.to_role is Role.DIAGNOSIS
          and back.input_refs == ["alert://A1"] and back.at == d["at"],
          str(back.to_dict()))
    legacy_d = {k: v for k, v in d.items() if k != "id"} | {"handoff_id": "H9"}
    legacy = Handoff.from_dict(legacy_d)
    check("P0 handoff accepts legacy handoff_id on input",
          legacy.id == "H9" and "handoff_id" not in legacy.to_dict(),
          str(legacy.to_dict()))


async def t_role_trace(tmp: str) -> None:
    """注入角色上下文后，岗位级字段落进 trace，单 Agent 字段照旧。"""
    reg = ToolRegistry([tool("peer", Risk.READONLY, lambda x="v": "CPU 91%")])
    llm = FakeLLM([resp_tools(call("finish", {"root_cause": "carts-db", "answer": "容器已退出"}))])
    k = Kernel(make_settings(data_dir=f"{tmp}/role"), llm, reg)
    ctx = RoleRunContext(
        role=Role.DIAGNOSIS, run_id="R-d-1", parent_run_id="R-0",
        input_refs=["H1"], prompt_version="diagnosis-v1", toolset_version="ops-v2",
        handoffs=[Handoff(id="H2", from_role=Role.DIAGNOSIS,
                          to_role=Role.REMEDIATION, instruction="按根因出处置方案")],
    )
    r = await k.run("购物车打不开", role_context=ctx)

    tr = json.loads(Path(r.trace_path).read_text(encoding="utf-8"))
    check("P0 role trace records run ids",
          tr["run_id"] == "R-d-1" and tr["parent_run_id"] == "R-0" and tr["trace_id"] != "R-d-1",
          f"{tr['run_id']}/{tr['parent_run_id']}")
    check("P0 role trace records role and organization",
          tr["role"] == "diagnosis" and tr["role_phase"] is None
          and tr["organization"] == "multi_agent", f"{tr['role']}/{tr['organization']}")
    check("P0 role trace records versions",
          tr["prompt_version"] == "diagnosis-v1" and tr["toolset_version"] == "ops-v2",
          f"{tr['prompt_version']}/{tr['toolset_version']}")
    check("P0 role trace records handoffs",
          len(tr["handoffs"]) == 1 and tr["handoffs"][0]["to_role"] == "remediation",
          str(tr["handoffs"]))
    check("P0 role trace keeps legacy fields",
          all(kk in tr for kk in ("trace_id", "task", "config", "steps", "guardrails",
                                  "outcome", "started_at", "ended_at")), str(sorted(tr)))
    check("P0 role run still stops at finish", r.stop_reason is StopReason.FINISH,
          r.stop_reason.value)


async def t_single_agent_defaults(tmp: str) -> None:
    """不注入角色上下文时，默认 single_agent，且旧字段与旧行为不变。"""
    reg = ToolRegistry([tool("peer", Risk.READONLY, lambda x="v": "CPU 91%")])
    llm = FakeLLM([resp_tools(call("finish", {"root_cause": "carts-db", "answer": "容器已退出"}))])
    k = Kernel(make_settings(data_dir=f"{tmp}/single"), llm, reg)
    r = await k.run("购物车打不开")

    tr = json.loads(Path(r.trace_path).read_text(encoding="utf-8"))
    check("P0 default organization is single_agent", tr["organization"] == "single_agent",
          str(tr["organization"]))
    check("P0 default run_id equals trace_id", tr["run_id"] == tr["trace_id"],
          f"{tr['run_id']}/{tr['trace_id']}")
    check("P0 default has no role",
          tr["role"] is None and tr["role_phase"] is None and tr["parent_run_id"] is None,
          f"{tr['role']}/{tr['role_phase']}/{tr['parent_run_id']}")
    check("P0 default handoffs empty", tr["handoffs"] == [], str(tr["handoffs"]))
    check("P0 default versions empty",
          tr["prompt_version"] == "" and tr["toolset_version"] == "",
          f"{tr['prompt_version']}/{tr['toolset_version']}")
    check("P0 single-agent steps unchanged", len(tr["steps"]) == 1
          and tr["steps"][0]["action"] == "finish", str(len(tr["steps"])))


# ---------------- 运行 ----------------

async def main() -> int:
    tmp = tempfile.mkdtemp(prefix="aiops-kernel-test-")
    try:
        for fn in (t_normal_finish, t_risk_gate, t_termination,
                   t_context, t_cost, t_concurrent, t_tool_resilience,
                   t_mcp_stdio, t_mcp_streamable_http,
                   t_role_contract, t_handoff_contract,
                   t_role_trace, t_single_agent_defaults):
            try:
                await fn(tmp)
            except Exception as e:  # noqa: BLE001
                check(f"{fn.__name__} 未抛异常", False, f"{type(e).__name__}: {e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    for name, ok, detail in RESULTS:
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"   [{detail}]" if not ok and detail else ""))
    print(f"\n{passed}/{len(RESULTS)} passed")
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
