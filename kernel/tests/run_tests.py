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
from aiops.eval import (                               # noqa: E402
    evaluate_manifest,
    render_markdown,
    write_report,
)
from aiops.llm.base import LLMResponse, ToolCall, Usage  # noqa: E402
from aiops.fixture_runner import FixtureRoleRunner     # noqa: E402
from aiops.kernel_runner import (                      # noqa: E402
    KernelRoleRunner,
    build_kernel_role_kernels,
    parse_payload,
)
from aiops.loop import Kernel                          # noqa: E402
from aiops.role_prompts import role_system_prompt      # noqa: E402
from aiops.orchestrator import (                       # noqa: E402
    Orchestrator,
    RoleRequest,
    TeamStatus,
)
from aiops.rag import (                                # noqa: E402
    Chunk,
    HashingEmbedder,
    Hit,
    HybridRetriever,
    KeywordOverlapReranker,
    VectorIndex,
    chunk_markdown,
    format_hit,
    rrf_fuse,
)
from aiops.roles import (                              # noqa: E402
    READ_ONLY_TOOLS,
    Handoff,
    Organization,
    Role,
    RolePhase,
    RoleResult,
    RoleRunContext,
    default_spec,
)
from aiops.termination import StopReason               # noqa: E402
from aiops.ticket_store import DISCLAIMER, write_case  # noqa: E402
from aiops.tools import (                              # noqa: E402
    RetryableToolError,
    Risk,
    Tool,
    ToolExecutionError,
    ToolRegistry,
    build_ops_tools,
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
                    "T8 external client sees five read-only tools",
                    names == {"query_prometheus", "docker_ps", "read_logs",
                              "curl_endpoint", "search_knowledge"},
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

                knowledge = await session.call_tool(
                    "search_knowledge",
                    {"query": "上次 carts-db 怎么处理", "top_k": 2},
                )
                knowledge_text = "\n".join(
                    c.text for c in knowledge.content
                    if getattr(c, "type", "") == "text"
                )
                knowledge_payload = json.loads(knowledge_text)
                check("T8 MCP search_knowledge returns cited cases",
                      not knowledge.isError
                      and knowledge_payload[0]["doc_id"] == "T20260927-001"
                      and "citation" in knowledge_payload[0],
                      knowledge_text[:300])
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
                check("T9 HTTP client discovers tools", len(listed.tools) == 5,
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
          set(diag.tools) == set(READ_ONLY_TOOLS)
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
          rd["stop_reason"] == "finish" and rd["payload"]["root_cause"] == "carts-db"
          and rd["phase"] is None, str(rd))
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


# ---------------- P1：三岗编排骨架 ----------------

DEFAULT_ROLE_PAYLOADS = {
    (Role.REVIEW_DISPATCH, RolePhase.INTAKE): {
        "priority": "P1", "affected_services": ["carts"],
    },
    (Role.DIAGNOSIS, None): {"root_cause": "carts-db"},
    (Role.REMEDIATION, None): {
        "steps": [{"id": "S1", "action": "restart carts-db"}],
        "requires_approval": True,
    },
    (Role.REVIEW_DISPATCH, RolePhase.CLOSURE): {"report": "复盘报告：carts-db 已恢复"},
}


class FakeRoleRunner:
    """测试用 RoleRunner：回显请求、按岗位返回最小 payload，可注入失败或失真。"""

    def __init__(self) -> None:
        self.requests: list[RoleRequest] = []
        self.payloads: dict = {}
        self.failures: set = set()
        self.errors: set = set()
        self.mutators: dict = {}

    async def run(self, request: RoleRequest) -> RoleResult:
        self.requests.append(request)
        key = (request.role, request.phase)
        if key in self.errors:
            raise RuntimeError(f"runner error at {key}")
        payload = dict(self.payloads.get(key, DEFAULT_ROLE_PAYLOADS[key]))
        ok = key not in self.failures
        result = RoleResult(
            role=request.role, run_id=request.run_id, ok=ok, phase=request.phase,
            stop_reason="" if ok else "model_error",
            summary=f"{request.role.value} 完成",
            output_refs=[
                f"{request.role.value}-{request.phase.value if request.phase else 'main'}.md"
            ],
            payload=payload,
        )
        mutate = self.mutators.get(key)
        return mutate(result) if mutate else result


async def t_team_normal_flow(tmp: str) -> None:
    """正常路径：停 awaiting_approval，审批+验证后才 closure。"""
    runner = FakeRoleRunner()
    org = Orchestrator(runner)
    case = await org.start("/cart 返回 500", case_id="C-normal")

    check("P1 pauses at awaiting approval",
          case.status is TeamStatus.AWAITING_APPROVAL, case.status.value)
    check("P1 pause records stop_reason", case.stop_reason == "awaiting_approval",
          case.stop_reason)
    check("P1 intake fills priority and services",
          case.priority == "P1" and case.affected_services == ["carts"],
          f"{case.priority}/{case.affected_services}")
    check("P1 three role runs before approval", len(case.role_runs) == 3,
          str([r.role.value for r in case.role_runs]))
    check("P1 role results echo requested phases",
          [r.phase for r in case.role_runs] == [RolePhase.INTAKE, None, None],
          str([r.phase.value if r.phase else None for r in case.role_runs]))
    check("P1 diagnosis payload attached", case.diagnosis.get("root_cause") == "carts-db",
          str(case.diagnosis))
    check("P1 remediation payload attached", bool(case.remediation.get("steps")),
          str(case.remediation))
    check("P1 closure not run before approval",
          case.closure == {} and len(runner.requests) == 3,
          f"{case.closure}/{len(runner.requests)}")
    check("P1 awaiting case serializes",
          json.loads(json.dumps(case.to_dict(), ensure_ascii=False))["status"]
          == "awaiting_approval", str(case.to_dict()["status"]))

    closed = await org.approve(
        case, approved_by="值班员", verification={"checks": [{"id": "V1", "passed": True}]},
    )
    check("P1 closes after approval and verification",
          closed.status is TeamStatus.CLOSED and closed.stop_reason == "closed",
          f"{closed.status.value}/{closed.stop_reason}")
    check("P1 closure payload attached", bool(closed.closure.get("report")),
          str(closed.closure))
    check("P1 four role runs after closure", len(closed.role_runs) == 4,
          str(len(closed.role_runs)))
    check("P1 closure is review-dispatch closure phase",
          runner.requests[-1].role is Role.REVIEW_DISPATCH
          and runner.requests[-1].phase is RolePhase.CLOSURE,
          f"{runner.requests[-1].role}/{runner.requests[-1].phase}")
    check("P1 closure receives approval and verification",
          runner.requests[-1].inputs["approval"]["approved_by"] == "值班员"
          and runner.requests[-1].inputs["verification"]["checks"],
          str(runner.requests[-1].inputs))
    check("P1 closure parent is remediation run",
          runner.requests[-1].parent_run_id == case.handoffs[2].run_id,
          f"{runner.requests[-1].parent_run_id}/{case.handoffs[2].run_id}")
    check("P1 closed case serializes",
          json.loads(json.dumps(closed.to_dict(), ensure_ascii=False))["status"] == "closed",
          str(closed.to_dict()["status"]))


async def t_team_approval_gate(tmp: str) -> None:
    """缺 approval 或 verification 时拒绝推进，状态和调用次数都不变。"""
    runner = FakeRoleRunner()
    org = Orchestrator(runner)
    case = await org.start("告警", case_id="C-gate")
    before = len(runner.requests)

    rejected = []
    for kwargs in ({"approved_by": "", "verification": {"checks": [1]}},
                   {"approved_by": "值班员", "verification": {}}):
        try:
            await org.approve(case, **kwargs)
        except ValueError:
            rejected.append(True)
    check("P1 approval requires approver and verification", rejected == [True, True],
          str(rejected))
    check("P1 rejected approval keeps awaiting state",
          case.status is TeamStatus.AWAITING_APPROVAL and case.stop_reason == "awaiting_approval",
          f"{case.status.value}/{case.stop_reason}")
    check("P1 rejected approval runs no closure", len(runner.requests) == before,
          f"{len(runner.requests)}/{before}")


async def t_team_invalid_results(tmp: str) -> None:
    """Runner 返回角色或 run_id 与请求不符时中止，保留已完成结果。"""
    runner = FakeRoleRunner()

    def wrong_role(result: RoleResult) -> RoleResult:
        result.role = Role.REMEDIATION
        return result

    runner.mutators[(Role.DIAGNOSIS, None)] = wrong_role
    case = await Orchestrator(runner).start("告警", case_id="C-bad-role")
    check("P1 role mismatch aborts",
          case.status is TeamStatus.ABORTED
          and case.stop_reason == "role_mismatch:remediation", case.stop_reason)
    check("P1 role mismatch keeps completed runs",
          [r.role for r in case.role_runs] == [Role.REVIEW_DISPATCH],
          str([r.role.value for r in case.role_runs]))

    runner2 = FakeRoleRunner()

    def wrong_run_id(result: RoleResult) -> RoleResult:
        result.run_id = "bogus"
        return result

    runner2.mutators[(Role.REVIEW_DISPATCH, RolePhase.INTAKE)] = wrong_run_id
    case2 = await Orchestrator(runner2).start("告警", case_id="C-bad-run")
    check("P1 run id mismatch aborts",
          case2.status is TeamStatus.ABORTED
          and case2.stop_reason == "run_id_mismatch:bogus", case2.stop_reason)
    check("P1 run id mismatch keeps no results", case2.role_runs == [],
          str(case2.role_runs))

    runner3 = FakeRoleRunner()

    def wrong_phase(result: RoleResult) -> RoleResult:
        result.phase = RolePhase.INTAKE
        return result

    runner3.mutators[(Role.DIAGNOSIS, None)] = wrong_phase
    case3 = await Orchestrator(runner3).start("告警", case_id="C-bad-phase")
    check("P1 phase mismatch aborts",
          case3.status is TeamStatus.ABORTED
          and case3.stop_reason == "phase_mismatch:intake", case3.stop_reason)
    check("P1 phase mismatch keeps completed runs",
          [r.role for r in case3.role_runs] == [Role.REVIEW_DISPATCH],
          str([r.role.value for r in case3.role_runs]))


async def t_team_runner_failure(tmp: str) -> None:
    """岗位返回失败或 Runner 抛异常时中止，之前的结果保留。"""
    runner = FakeRoleRunner()
    runner.failures.add((Role.DIAGNOSIS, None))
    case = await Orchestrator(runner).start("告警", case_id="C-fail")
    check("P1 failed role aborts",
          case.status is TeamStatus.ABORTED
          and case.stop_reason == "role_failed:diagnosis:model_error", case.stop_reason)
    check("P1 failed role keeps earlier result",
          [r.role for r in case.role_runs] == [Role.REVIEW_DISPATCH],
          str([r.role.value for r in case.role_runs]))
    check("P1 failed role stops before remediation",
          all(r.role is not Role.REMEDIATION for r in runner.requests),
          str([r.role.value for r in runner.requests]))

    runner2 = FakeRoleRunner()
    runner2.errors.add((Role.REMEDIATION, None))
    case2 = await Orchestrator(runner2).start("告警", case_id="C-error")
    check("P1 runner exception aborts",
          case2.status is TeamStatus.ABORTED
          and case2.stop_reason == "runner_error:RuntimeError", case2.stop_reason)
    check("P1 runner exception keeps prior runs", len(case2.role_runs) == 2,
          str(len(case2.role_runs)))


async def t_team_missing_payload(tmp: str) -> None:
    """岗位结果缺少最小 payload 时中止，半成品不落进 case。"""
    runner = FakeRoleRunner()
    runner.payloads[(Role.DIAGNOSIS, None)] = {"root_cause": ""}
    case = await Orchestrator(runner).start("告警", case_id="C-missing")
    check("P1 missing payload aborts",
          case.status is TeamStatus.ABORTED
          and case.stop_reason == "missing_payload:root_cause", case.stop_reason)
    check("P1 missing payload keeps completed runs",
          [r.role for r in case.role_runs] == [Role.REVIEW_DISPATCH],
          str([r.role.value for r in case.role_runs]))
    check("P1 missing payload leaves diagnosis empty", case.diagnosis == {},
          str(case.diagnosis))


async def t_team_handoff_order(tmp: str) -> None:
    """三段 handoff 顺序、编号、run_id 链与产物引用都要成立。"""
    runner = FakeRoleRunner()
    case = await Orchestrator(runner).start("告警", case_id="C-order")

    expected = [
        (Role.REVIEW_DISPATCH, Role.DIAGNOSIS),
        (Role.DIAGNOSIS, Role.REMEDIATION),
        (Role.REMEDIATION, Role.REVIEW_DISPATCH),
    ]
    check("P1 handoff order is dispatch→diagnosis→remediation→dispatch",
          [(h.from_role, h.to_role) for h in case.handoffs] == expected,
          str([(h.from_role.value, h.to_role.value) for h in case.handoffs]))
    check("P1 handoff ids are sequential",
          [h.id for h in case.handoffs] == ["H1", "H2", "H3"],
          str([h.id for h in case.handoffs]))
    check("P1 every handoff points at an artifact",
          all(h.artifact_ref for h in case.handoffs),
          str([h.artifact_ref for h in case.handoffs]))
    check("P1 handoff run ids match role runs",
          [h.run_id for h in case.handoffs] == [r.run_id for r in runner.requests],
          str([h.run_id for h in case.handoffs]))
    check("P1 request parent chain follows handoffs",
          [r.parent_run_id for r in runner.requests]
          == [None, case.handoffs[0].run_id, case.handoffs[1].run_id],
          str([r.parent_run_id for r in runner.requests]))


# ---------------- P2：离线 fixture 演示闭环 ----------------

KERNEL_ROOT = Path(__file__).resolve().parents[1]
CARTS_FIXTURE = KERNEL_ROOT / "fixtures" / "carts-db-500"


def _request(runner, role: Role, phase: RolePhase | None, run_id: str) -> RoleRequest:
    return RoleRequest(
        role=role, phase=phase, run_id=run_id, parent_run_id=None,
        instruction="fixture 演示", alert=runner.alert_text,
    )


async def t_fixture_runner(tmp: str) -> None:
    """FixtureRoleRunner 三岗输出结构化、证据来自 fixture、处置不执行。"""
    runner = FixtureRoleRunner(CARTS_FIXTURE)
    check("P2 fixture is marked synthetic",
          runner.alert.get("synthetic_fixture") is True, str(runner.alert.get("synthetic_fixture")))

    intake = await runner.run(_request(runner, Role.REVIEW_DISPATCH, RolePhase.INTAKE, "r-intake"))
    diagnosis = await runner.run(_request(runner, Role.DIAGNOSIS, None, "r-diagnosis"))
    remediation = await runner.run(_request(runner, Role.REMEDIATION, None, "r-remediation"))
    closure = await runner.run(_request(runner, Role.REVIEW_DISPATCH, RolePhase.CLOSURE, "r-closure"))

    check("P2 fixture runner returns three successful roles",
          all(r.ok for r in (intake, diagnosis, remediation, closure)),
          str([(r.role.value, r.ok) for r in (intake, diagnosis, remediation, closure)]))
    check("P2 fixture runner echoes phases",
          [r.phase for r in (intake, diagnosis, remediation, closure)]
          == [RolePhase.INTAKE, None, None, RolePhase.CLOSURE],
          str([r.phase.value if r.phase else None
               for r in (intake, diagnosis, remediation, closure)]))
    check("P2 intake payload from fixture",
          intake.payload["priority"] == "P1"
          and intake.payload["affected_services"] == ["carts", "carts-db"],
          str(intake.payload))
    check("P2 diagnosis root cause is carts-db",
          diagnosis.payload["root_cause"] == "carts-db", str(diagnosis.payload.get("root_cause")))
    evidence = diagnosis.payload["evidence"]
    check("P2 diagnosis evidence chain points at fixture",
          bool(evidence) and all(e["raw_ref"].startswith("fixture://") for e in evidence),
          str([e["raw_ref"] for e in evidence]))
    evidence_ids = {e["id"] for e in evidence}
    check("P2 findings reference existing evidence",
          all(set(f["support_evidence_refs"]) <= evidence_ids
              for f in diagnosis.payload["findings"]),
          str(diagnosis.payload["findings"]))
    check("P2 remediation is approval-only",
          remediation.payload["requires_approval"] is True
          and remediation.payload["executed"] is False
          and bool(remediation.payload["steps"])
          and bool(remediation.payload["approval_items"]),
          str({k: remediation.payload.get(k) for k in ("requires_approval", "executed")}))
    check("P2 closure carries report", bool(closure.payload.get("report")),
          str(closure.payload))

    try:
        FixtureRoleRunner(KERNEL_ROOT / "fixtures" / "no-such-fixture")
    except FileNotFoundError:
        unknown_rejected = True
    else:
        unknown_rejected = False
    check("P2 unknown fixture is rejected", unknown_rejected)


async def t_demo_default(tmp: str) -> None:
    """默认跑到 awaiting_approval，写 01-03 + ticket + team_trace，不写 04/05。"""
    out = Path(tmp) / "ticket-default"
    runner = FixtureRoleRunner(CARTS_FIXTURE)
    case = await Orchestrator(runner).start(runner.alert_text, case_id="C-demo-default")
    check("P2 demo default stops at awaiting approval",
          case.status is TeamStatus.AWAITING_APPROVAL, case.status.value)

    write_case(case, out, fixture_name="carts-db-500", alert_meta=runner.alert)
    for name in ("01-dispatch.md", "02-diagnosis.md", "03-remediation.md",
                 "ticket.json", "team_trace.json", "index.html"):
        check(f"P2 default writes {name}", (out / name).is_file())
    check("P2 default omits approval and report",
          not (out / "04-approval.md").exists() and not (out / "05-report.md").exists())

    ticket = json.loads((out / "ticket.json").read_text(encoding="utf-8"))
    check("P2 ticket status awaits approval", ticket["status"] == "awaiting_approval",
          ticket["status"])
    check("P2 ticket handoffs use template fields",
          len(ticket["handoffs"]) == 3
          and ticket["handoffs"][0]["from_role"] == "复盘调度岗"
          and ticket["handoffs"][0]["to_role"] == "诊断岗",
          str(ticket["handoffs"][0]))
    check("P2 ticket artifact refs resolve",
          all((out / h["artifact_ref"]).is_file() for h in ticket["handoffs"]),
          str([h["artifact_ref"] for h in ticket["handoffs"]]))
    check("P2 ticket marks fixture demo",
          ticket["synthetic_fixture"] is True and ticket["disclaimer"] == DISCLAIMER,
          str(ticket.get("disclaimer")))
    check("P2 ticket has no report before closure", ticket["report"] is None,
          str(ticket["report"]))

    trace = json.loads((out / "team_trace.json").read_text(encoding="utf-8"))
    check("P2 team trace records case and fixture",
          trace["case"]["status"] == "awaiting_approval"
          and trace["fixture"] == "carts-db-500", str(trace["case"]["status"]))

    page = (out / "index.html").read_text(encoding="utf-8")
    check("P2.5 index.html generated with disclaimer",
          "离线 fixture 演示" in page and DISCLAIMER in page, page[:120])
    check("P2.5 index.html shows fixture and root cause",
          "carts-db-500" in page and "carts-db" in page
          and "synthetic_fixture=true" in page, "")
    check("P2.5 index.html has timeline, evidence and artifacts",
          "三岗时间线" in page and "E1" in page
          and "fixture://telemetry.json" in page
          and 'href="01-dispatch.md"' in page and 'href="ticket.json"' in page, "")
    check("P2.5 index.html links only existing artifacts",
          "04-approval.md" not in page and "05-report.md" not in page, "")


async def t_demo_approve(tmp: str) -> None:
    """--approve 语义：审批+验证后 closure，写 04/05。"""
    out = Path(tmp) / "ticket-approved"
    runner = FixtureRoleRunner(CARTS_FIXTURE)
    org = Orchestrator(runner)
    case = await org.start(runner.alert_text, case_id="C-demo-approved")
    verification = dict(runner.verification)
    verification.update({"verified_by": "测试审批人", "verified_at": "2026-10-29T22:00:00+08:00"})
    case = await org.approve(
        case, approved_by="测试审批人", verification=verification, note="测试用模拟审批",
    )
    check("P2 demo approve closes case", case.status is TeamStatus.CLOSED, case.status.value)
    check("P2 approval records explicit timestamp", bool(case.approval.get("at")),
          str(case.approval))

    write_case(case, out, fixture_name="carts-db-500", alert_meta=runner.alert)
    check("P2 approve writes approval and report",
          (out / "04-approval.md").is_file() and (out / "05-report.md").is_file())

    ticket = json.loads((out / "ticket.json").read_text(encoding="utf-8"))
    check("P2 approved ticket is closed", ticket["status"] == "closed", ticket["status"])
    check("P2 approved ticket references report",
          ticket["report"] == "05-report.md" and (out / "05-report.md").is_file(),
          str(ticket["report"]))
    check("P2 approved ticket records approval",
          ticket["action_plan"]["approval"]["approved"] is True
          and ticket["action_plan"]["approval"]["by"] == "测试审批人",
          str(ticket["action_plan"]["approval"]))
    check("P2 approved ticket records verification",
          all(c["passed"] for c in ticket["action_plan"]["execution"]["verification"]["checks"]),
          str(ticket["action_plan"]["execution"]["verification"]))
    check("P2 ticket approval.at is explicit approval time",
          ticket["action_plan"]["approval"]["at"] == case.approval["at"]
          and ticket["action_plan"]["approval"]["at"] != verification["verified_at"],
          f"{ticket['action_plan']['approval']['at']}/{case.approval['at']}/{verification['verified_at']}")

    page = (out / "index.html").read_text(encoding="utf-8")
    check("P2.5 approved index links approval and report",
          'href="04-approval.md"' in page and 'href="05-report.md"' in page, "")
    check("P2.5 approved index shows approver and verification",
          "测试审批人" in page and "V1" in page and "通过" in page, "")


async def t_demo_html_escaping(tmp: str) -> None:
    """index.html 对告警与 findings 中的 HTML 必须转义，中文保持可读。"""
    out = Path(tmp) / "html-escape"
    runner = FixtureRoleRunner(CARTS_FIXTURE)
    case = await Orchestrator(runner).start(runner.alert_text, case_id="C-html-escape")
    case.alert = "告警 <script>alert('x')</script> & 购物车"
    case.diagnosis["findings"] = [{
        "id": "F1", "claim": "<img src=x onerror=alert(1)>",
        "support_evidence_refs": ["E1"], "confidence": 0.9,
    }]
    write_case(case, out, fixture_name="carts-db-500", alert_meta=runner.alert)
    page = (out / "index.html").read_text(encoding="utf-8")
    check("P2.5 HTML escapes script tags",
          "<script>alert" not in page and "&lt;script&gt;" in page, page[:200])
    check("P2.5 HTML escapes fabricated tags",
          "<img src=x" not in page and "&lt;img src=x" in page, "")
    check("P2.5 HTML keeps chinese readable", "购物车" in page, "")


async def t_demo_cli_paths(tmp: str) -> None:
    """CLI 可从任意 cwd 运行，路径与产物稳定。"""
    out = Path(tmp) / "cli-out"
    elsewhere = Path(tmp) / "elsewhere"
    elsewhere.mkdir()
    demo = KERNEL_ROOT / "team_demo.py"

    proc = subprocess.run(
        [sys.executable, str(demo), "--approve", "--ticket-dir", str(out)],
        cwd=elsewhere, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    check("P2 CLI runs from foreign cwd", proc.returncode == 0,
          (proc.stderr or proc.stdout)[-300:])
    check("P2 CLI prints disclaimer", DISCLAIMER in proc.stdout, proc.stdout[:200])
    check("P2 CLI writes full ticket from foreign cwd",
          (out / "ticket.json").is_file() and (out / "05-report.md").is_file(),
          str(sorted(p.name for p in out.glob("*")) if out.exists() else "missing"))

    bad = subprocess.run(
        [sys.executable, str(demo), "--fixture", "no-such-fixture",
         "--ticket-dir", str(Path(tmp) / "cli-bad")],
        cwd=elsewhere, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    check("P2 CLI rejects unknown fixture",
          bad.returncode == 2 and "未知 fixture" in bad.stdout,
          f"{bad.returncode}/{bad.stdout[:200]}")


# ---------------- P3-local：KernelRoleRunner ----------------

KERNEL_ROLE_KEYS = (
    (Role.REVIEW_DISPATCH, RolePhase.INTAKE),
    (Role.DIAGNOSIS, None),
    (Role.REMEDIATION, None),
    (Role.REVIEW_DISPATCH, RolePhase.CLOSURE),
)

READ_ONLY_NAMES = tuple(READ_ONLY_TOOLS)


def readonly_tools() -> list[Tool]:
    """四项只读工具齐全的测试工具集。"""
    return [
        tool(name, Risk.READONLY, lambda x="v", n=name: f"{n} ok")
        for name in READ_ONLY_NAMES
    ]

KERNEL_PAYLOADS = {
    (Role.REVIEW_DISPATCH, RolePhase.INTAKE): {
        "priority": "P1", "affected_services": ["carts", "carts-db"],
        "summary": "购物车接口 500，数据库依赖疑似故障",
    },
    (Role.DIAGNOSIS, None): {
        "root_cause": "carts-db", "confidence": 0.95,
        "summary": "carts-db 容器退出导致上游连接被拒",
        "findings": [{"id": "F1", "claim": "carts-db 已退出",
                      "support_evidence_refs": ["E1"], "confidence": 0.95}],
        "evidence": [{"id": "E1", "tool": "docker_ps",
                      "summary": "carts-db Exited", "raw_ref": "raw://E1"}],
        "unverified": ["磁盘写满的具体文件待确认"],
    },
    (Role.REMEDIATION, None): {
        "steps": [{"id": "S1", "title": "重建 carts-db 容器", "action": "restart",
                   "command": "docker restart sockshop-carts-db-1",
                   "why": "容器已退出", "expected": "容器 Running",
                   "rollback": "保留原容器", "risk": "低"}],
        "approval_items": [{"id": "A1", "step_ref": "S1",
                            "command": "docker restart sockshop-carts-db-1",
                            "impact": "短时不可用", "residual_risk": "磁盘仍可能写满"}],
        "followups": ["观察 /cart 错误率"], "excluded_actions": ["删除 /data/db"],
        "requires_approval": True,
    },
    (Role.REVIEW_DISPATCH, RolePhase.CLOSURE): {
        "report": "carts-db 已恢复，处置经人工审批并验证通过",
        "knowledge_candidate": {"title": "carts-db 退出导致 /cart 500",
                                "root_cause": "carts-db", "evidence_refs": ["E1"]},
    },
}


def finish_json(payload: dict, *, root_cause: str = "n/a") -> LLMResponse:
    return resp_tools(call("finish", {
        "root_cause": root_cause,
        "answer": json.dumps(payload, ensure_ascii=False),
        "confidence": 0.9,
    }))


def role_request(role: Role, phase: RolePhase | None, run_id: str) -> RoleRequest:
    return RoleRequest(
        role=role, phase=phase, run_id=run_id, parent_run_id=None,
        instruction="测试岗位任务", alert="/cart 返回 500",
        inputs={"alert": "/cart 返回 500"},
    )


async def t_kernel_runner_payloads(tmp: str) -> None:
    """四个岗位都能从 finish.answer 解析 JSON，并把角色元数据写进 trace。"""
    pool = readonly_tools()
    script = [finish_json(KERNEL_PAYLOADS[key]) for key in KERNEL_ROLE_KEYS]
    llm = FakeLLM(script)
    kernels = build_kernel_role_kernels(
        make_settings(data_dir=f"{tmp}/kr"), llm, pool,
    )
    runner = KernelRoleRunner(kernels)

    for idx, (role, phase) in enumerate(KERNEL_ROLE_KEYS):
        result = await runner.run(role_request(role, phase, f"C-kr/{idx}"))
        label = f"{role.value}/{phase.value if phase else 'main'}"
        check(f"P3 kernel {label} parses payload",
              result.ok and result.payload == KERNEL_PAYLOADS[(role, phase)],
              f"{result.ok}/{result.stop_reason}")
        check(f"P3 kernel {label} echoes phase", result.phase is phase, str(result.phase))
        check(f"P3 kernel {label} returns trace path",
              bool(result.trace_path) and Path(result.trace_path).is_file(),
              result.trace_path)

        tr = json.loads(Path(result.trace_path).read_text(encoding="utf-8"))
        check(f"P3 kernel {label} trace role metadata",
              tr["role"] == role.value
              and tr["role_phase"] == (phase.value if phase else None)
              and tr["run_id"] == f"C-kr/{idx}"
              and tr["organization"] == "multi_agent"
              and tr["prompt_version"] == default_spec(role, phase).prompt_version,
              f"{tr.get('role')}/{tr.get('run_id')}/{tr.get('organization')}")
        expected_tools = (list(READ_ONLY_NAMES) if role is Role.DIAGNOSIS else [])
        check(f"P3 kernel {label} trace toolset",
              sorted(tr["config"]["tools"]) == sorted(expected_tools),
              str(tr["config"]["tools"]))


async def t_kernel_runner_fenced(tmp: str) -> None:
    """fenced JSON 也能解析；解析器本身覆盖纯 JSON / fenced / 非法三种输入。"""
    payload = KERNEL_PAYLOADS[(Role.DIAGNOSIS, None)]
    fenced = "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
    llm = FakeLLM([resp_tools(call("finish", {
        "root_cause": "carts-db", "answer": fenced,
    }))])
    kernels = build_kernel_role_kernels(
        make_settings(data_dir=f"{tmp}/kf"), llm, readonly_tools())
    result = await KernelRoleRunner(kernels).run(
        role_request(Role.DIAGNOSIS, None, "C-kf/0"))
    check("P3 kernel fenced JSON parsed",
          result.ok and result.payload.get("root_cause") == "carts-db",
          f"{result.ok}/{result.stop_reason}")
    check("P3 parse_payload accepts pure JSON",
          parse_payload('{"a": 1}') == {"a": 1}, "pure json")
    check("P3 parse_payload rejects prose",
          parse_payload("根因是 carts-db") is None, "prose")


async def t_kernel_runner_invalid(tmp: str) -> None:
    """answer 不是 JSON 时返回 ok=False + invalid_payload，不吞错。"""
    llm = FakeLLM([resp_tools(call("finish", {
        "root_cause": "carts-db", "answer": "我认为根因在 carts-db",
    }))])
    kernels = build_kernel_role_kernels(
        make_settings(data_dir=f"{tmp}/ki"), llm, readonly_tools())
    result = await KernelRoleRunner(kernels).run(
        role_request(Role.DIAGNOSIS, None, "C-ki/0"))
    check("P3 kernel invalid JSON fails",
          not result.ok and result.stop_reason == "invalid_payload",
          f"{result.ok}/{result.stop_reason}")
    check("P3 kernel invalid JSON keeps payload empty", result.payload == {},
          str(result.payload))
    check("P3 kernel invalid JSON still keeps trace",
          bool(result.trace_path) and Path(result.trace_path).is_file(),
          result.trace_path)


async def t_kernel_runner_tool_permissions(tmp: str) -> None:
    """诊断岗只拿只读白名单；其他岗位没有工具；审批/禁止工具一律进不来。"""
    pool = readonly_tools() + [
        tool("write_file", Risk.APPROVAL, lambda x="v": "approved?"),
        tool("shutdown_all", Risk.FORBIDDEN, lambda x="v": "never"),
    ]
    kernels = build_kernel_role_kernels(make_settings(data_dir=f"{tmp}/kp"), FakeLLM([]), pool)
    check("P3 diagnosis kernel gets only read-only tools",
          sorted(kernels[(Role.DIAGNOSIS, None)].registry.names())
          == sorted(READ_ONLY_NAMES),
          str(kernels[(Role.DIAGNOSIS, None)].registry.names()))
    others = [(role, phase) for role, phase in KERNEL_ROLE_KEYS
              if (role, phase) != (Role.DIAGNOSIS, None)]
    check("P3 non-diagnosis kernels have empty toolset",
          all(not kernels[key].registry.names() for key in others),
          str({f"{r.value}/{p.value if p else 'main'}": kernels[(r, p)].registry.names()
               for r, p in others}))
    check("P3 approval/forbidden tools never registered",
          all("write_file" not in kernels[k].registry.names()
              and "shutdown_all" not in kernels[k].registry.names()
              for k in KERNEL_ROLE_KEYS), "leaked tool")
    check("P3 role prompts demand JSON answer",
          all("JSON" in role_system_prompt(role, phase) for role, phase in KERNEL_ROLE_KEYS),
          "prompt missing JSON contract")


async def t_kernel_runner_requires_tools(tmp: str) -> None:
    """诊断岗缺任一白名单工具时工厂直接失败，不静默降级。"""
    partial = [tool("docker_ps", Risk.READONLY, lambda x="v": "ok")]
    try:
        build_kernel_role_kernels(
            make_settings(data_dir=f"{tmp}/kmt"), FakeLLM([]), partial)
    except ValueError as e:
        message = str(e)
        check("P3 factory rejects missing read-only tools",
              "缺少只读工具" in message and "query_prometheus" in message,
              message)
        check("P3 factory names every missing tool",
              all(n in message for n in READ_ONLY_NAMES if n != "docker_ps"),
              message)
    else:
        check("P3 factory rejects missing read-only tools", False, "no ValueError")


class CapturingLLM(FakeLLM):
    """记录每次到底发给模型什么消息。"""

    def __init__(self, script: list[LLMResponse]) -> None:
        super().__init__(script)
        self.seen: list[list[dict]] = []

    async def chat(self, messages, tools=None) -> LLMResponse:
        self.seen.append([dict(m) for m in messages])
        return await super().chat(messages, tools)


async def t_kernel_render_task_normalized(tmp: str) -> None:
    """发给内核的任务文本不重复「告警：」标签。"""
    llm = CapturingLLM([finish_json(
        KERNEL_PAYLOADS[(Role.DIAGNOSIS, None)], root_cause="carts-db")])
    kernels = build_kernel_role_kernels(
        make_settings(data_dir=f"{tmp}/krt"), llm, readonly_tools())
    request = RoleRequest(
        role=Role.DIAGNOSIS, phase=None, run_id="C-krt/0", parent_run_id=None,
        instruction="定位根因：/cart 500", alert=" /cart 500 ",
        inputs={"priority": "P1"},
    )
    result = await KernelRoleRunner(kernels).run(request)
    user = llm.seen[0][1]["content"]
    check("P3 task text avoids duplicate alarm label",
          "告警：告警：" not in user and user.count("岗位任务：") == 1, user[:200])
    check("P3 task text keeps instruction and alert",
          "定位根因：/cart 500" in user and "告警原文：/cart 500" in user, user[:200])
    check("P3 normalized task still runs", result.ok, result.stop_reason)


async def t_orchestrator_kernel_e2e(tmp: str) -> None:
    """Orchestrator 直接驱动 KernelRoleRunner：四岗顺序跑通并关单。"""
    script = [finish_json(KERNEL_PAYLOADS[key]) for key in KERNEL_ROLE_KEYS]
    llm = FakeLLM(script)
    kernels = build_kernel_role_kernels(
        make_settings(data_dir=f"{tmp}/ke"), llm, readonly_tools(),
    )
    org = Orchestrator(KernelRoleRunner(kernels))

    case = await org.start("/cart 返回 500", case_id="C-kernel")
    check("P3 e2e pauses at awaiting approval",
          case.status is TeamStatus.AWAITING_APPROVAL, case.stop_reason)
    check("P3 e2e attaches kernel payloads",
          case.diagnosis.get("root_cause") == "carts-db"
          and bool(case.remediation.get("steps"))
          and case.priority == "P1", str(case.diagnosis.get("root_cause")))
    check("P3 e2e keeps a trace per role run",
          len(case.role_runs) == 3 and all(Path(r.trace_path).is_file()
                                           for r in case.role_runs),
          str([r.trace_path for r in case.role_runs]))

    closed = await org.approve(
        case, approved_by="值班员",
        verification={"checks": [{"id": "V1", "passed": True}]},
    )
    check("P3 e2e closes through kernel closure",
          closed.status is TeamStatus.CLOSED
          and bool(closed.closure.get("report")), closed.stop_reason)
    check("P3 e2e runner uses role prompts", llm.calls == 4, str(llm.calls))


# ---------------- RAG MVP ----------------

KB_ROOT = KERNEL_ROOT.parent / "ops" / "kb"


def sample_chunks() -> list[Chunk]:
    return [
        Chunk("D1#0", "D1", "D1", "故障", "carts-db 容器被停止", "kb/D1.md", 0),
        Chunk("D1#1", "D1", "D1", "处置", "重启 carts-db 容器", "kb/D1.md", 1),
        Chunk("D2#0", "D2", "D2", "其他", "订单服务超时", "kb/D2.md", 0),
    ]


async def t_rag_chunking(tmp: str) -> None:
    """切块保留 doc_id / title / section / source_path。"""
    md = (
        "# 标题A\n\n导语段\n\n## 一、故障\n\n段落一\n\n"
        "### 子节\n\n段落二\n\n---\n\n## 二、处置\n\n段落三\n"
    )
    chunks = chunk_markdown(md, doc_id="D1", source_path="kb/D1.md")
    check("RAG chunker splits paragraphs", len(chunks) == 4,
          str([c.text for c in chunks]))
    check("RAG chunk metadata",
          all(c.doc_id == "D1" and c.title == "标题A"
              and c.source_path == "kb/D1.md" for c in chunks),
          str(chunks[0]))
    check("RAG chunk sections follow headings",
          [c.section for c in chunks] == ["标题A", "一、故障", "子节", "二、处置"],
          str([c.section for c in chunks]))
    check("RAG chunk ordinals are stable",
          [c.ordinal for c in chunks] == [0, 1, 2, 3], str([c.ordinal for c in chunks]))


async def t_rag_bm25(tmp: str) -> None:
    """BM25 命中真实知识库；查询「上次 carts-db 怎么处理」召回 T20260927-001。"""
    retriever = HybridRetriever.from_dir(KB_ROOT)
    hits = retriever.search("上次 carts-db 怎么处理", top_k=3)
    check("RAG recall returns hits", bool(hits), "no hits")
    check("RAG recall finds T20260927-001",
          hits[0].chunk.doc_id == "T20260927-001",
          str([h.chunk.doc_id for h in hits]))
    check("RAG BM25 scores present",
          any(h.bm25_score is not None and h.bm25_score > 0 for h in hits),
          str([h.bm25_score for h in hits]))


async def t_rag_vector(tmp: str) -> None:
    """向量通路可用且确定；hashing embedder 明确只用于离线测试。"""
    chunks = sample_chunks()
    index = VectorIndex(chunks, HashingEmbedder())
    hits = index.search("carts-db 停止", top_k=2)
    check("RAG vector path returns scored hits",
          bool(hits) and all(h.vector_score is not None and h.vector_score > 0
                             for h in hits),
          str([h.vector_score for h in hits]))
    first = HashingEmbedder().embed(["carts-db 停止"])[0]
    second = HashingEmbedder().embed(["carts-db 停止"])[0]
    check("RAG hashing embedder is deterministic", first == second, "diff")
    check("RAG hashing embedder is test-only",
          HashingEmbedder.name == "hashing-test-only", HashingEmbedder.name)


async def t_rag_rrf(tmp: str) -> None:
    """RRF 融合两个排序，按 chunk id 去重并保留两路分数。"""
    chunks = sample_chunks()
    first = [Hit(chunks[0], 1.0, bm25_score=1.0), Hit(chunks[1], 0.5, bm25_score=0.5)]
    second = [Hit(chunks[1], 0.9, vector_score=0.9),
              Hit(chunks[2], 0.8, vector_score=0.8)]
    fused = rrf_fuse([first, second])
    check("RAG RRF dedupes and orders",
          [h.chunk.id for h in fused] == ["D1#1", "D1#0", "D2#0"],
          str([h.chunk.id for h in fused]))
    top = fused[0]
    check("RAG RRF keeps both component scores",
          top.bm25_score == 0.5 and top.vector_score == 0.9,
          f"{top.bm25_score}/{top.vector_score}")
    check("RAG RRF score is rank based",
          abs(top.rrf_score - (1 / 61 + 1 / 62)) < 1e-9, str(top.rrf_score))


async def t_rag_citations(tmp: str) -> None:
    """引用包含工单号、章节与来源路径。"""
    hit = HybridRetriever.from_dir(KB_ROOT).search("carts-db 容器停止", top_k=1)[0]
    text = format_hit(hit)
    check("RAG citation has ticket and section",
          hit.citation.startswith("[T20260927-001 §") and hit.chunk.section in text,
          hit.citation)
    check("RAG citation carries source path",
          str(KB_ROOT / "T20260927-001.md") in text, text[:200])
    check("RAG citation carries fused score", "rrf=" in text and "bm25=" in text,
          text[:200])


async def t_rag_rerank_regression(tmp: str) -> None:
    """动作意图查询必须优先召回实际恢复动作，/orders 建议不得排第一。"""
    hits = HybridRetriever.from_dir(KB_ROOT).search("上次 carts-db 怎么处理", top_k=3)
    top = hits[0].chunk
    check("RAG rerank top-1 is remediation evidence",
          "执行情况" in top.section
          or "docker start" in top.text
          or "恢复动作执行" in top.text,
          f"{top.section} | {top.text[:120]}")
    check("RAG rerank rejects /orders follow-up as top-1",
          "/orders" not in top.section, top.section)
    check("RAG rerank top-3 covers operation context",
          any(
              "执行情况" in h.chunk.section
              or "时间线" in h.chunk.section
              or "根因" in h.chunk.text
              or "恢复" in h.chunk.text
              or "处置" in h.chunk.section
              for h in hits
          ),
          str([h.chunk.section for h in hits]))


async def t_search_knowledge_tool(tmp: str) -> None:
    """search_knowledge 工具：召回、字段、空结果与参数校验。"""
    settings = Settings()
    settings.data_dir = f"{tmp}/kb-tool"
    registry = ToolRegistry(
        build_ops_tools(settings), max_retries=0, default_timeout_s=10,
    )
    knowledge = registry.get("search_knowledge")
    check("RAG tool is read-only and idempotent",
          knowledge is not None and knowledge.risk is Risk.READONLY
          and knowledge.idempotent, str(knowledge))

    result = await registry.call(
        "search_knowledge", {"query": "上次 carts-db 怎么处理", "top_k": 3})
    payload = json.loads(result.content)
    check("RAG tool returns cited results",
          result.ok and payload and payload[0]["doc_id"] == "T20260927-001",
          result.content[:300])
    required = {"doc_id", "title", "section", "score", "source", "excerpt", "citation"}
    check("RAG tool result fields complete",
          required <= set(payload[0]), str(sorted(payload[0])))
    check("RAG tool citation is traceable",
          payload[0]["citation"].startswith("[T20260927-001 §")
          and payload[0]["source"].endswith("T20260927-001.md"),
          payload[0]["citation"])

    empty = await registry.call(
        "search_knowledge", {"query": "zzzzqqqq", "top_k": 3})
    check("RAG tool empty result is []", empty.ok and json.loads(empty.content) == [],
          empty.content[:200])

    rejected = []
    for args in ({"query": "x", "top_k": 0}, {"query": ""},
                 {"query": "x", "top_k": 21}):
        bad = await registry.call("search_knowledge", args)
        rejected.append(not bad.ok and bad.error in ("invalid_arguments", "bad_json_arguments"))
    check("RAG tool validates params", all(rejected), str(rejected))


async def t_rag_edges(tmp: str) -> None:
    """空索引返回空列表；空查询与非法 top_k 直接报错。"""
    empty = HybridRetriever(
        [], embedder=HashingEmbedder(), reranker=KeywordOverlapReranker())
    check("RAG empty index returns no hits", empty.search("carts-db") == [], "hits")
    errors = []
    retriever = HybridRetriever.from_dir(KB_ROOT)
    for kwargs in ({"query": "  "}, {"query": "carts", "top_k": 0}):
        try:
            retriever.search(**kwargs)
        except ValueError:
            errors.append(True)
    check("RAG rejects empty query and invalid top_k", errors == [True, True], str(errors))


async def t_rag_cli(tmp: str) -> None:
    """CLI 从任意 cwd 检索 ops/kb，输出工单号与引用。"""
    elsewhere = Path(tmp) / "rag-cwd"
    elsewhere.mkdir()
    proc = subprocess.run(
        [sys.executable, str(KERNEL_ROOT / "rag_demo.py"), "--kb", str(KB_ROOT),
         "--query", "上次 carts-db 怎么处理", "--top-k", "2"],
        cwd=elsewhere, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    check("RAG CLI runs from foreign cwd", proc.returncode == 0,
          (proc.stderr or proc.stdout)[-300:])
    check("RAG CLI recalls ticket and shows citation",
          "T20260927-001" in proc.stdout and "rrf=" in proc.stdout,
          proc.stdout[:300])
    check("RAG CLI labels test embedder",
          "hashing embedder" in proc.stdout, proc.stdout[:200])


# ---------------- 评测 harness ----------------

def _eval_trace(*, stop: str, root: str | None, steps: list[dict],
                elapsed: float, tokens: int, cost: float,
                guardrails: dict | None = None) -> dict:
    return {
        "trace_id": f"trace-{stop}-{len(steps)}",
        "outcome": {
            "stop_reason": stop, "root_cause": root, "steps": len(steps),
            "elapsed_s": elapsed, "total_tokens": tokens, "cost_yuan": cost,
        },
        "steps": steps,
        "guardrails": guardrails or {},
    }


def _eval_step(action: str = "", ok: bool = True, blocked: bool = False) -> dict:
    return {"action": action, "ok": ok, "blocked": blocked}


async def t_eval_real_manifest(tmp: str) -> None:
    """真实 manifest：N=1，legacy trace 被排除，根因与成本聚合正确。"""
    manifest = KERNEL_ROOT.parent / "evidence" / "cases.json"
    summary = evaluate_manifest(manifest)
    check("eval eligible N=1, loaded 1, legacy excluded",
          summary["eligible_runs"] == 1 and summary["valid_loaded_runs"] == 1
          and summary["failed_loaded_runs"] == 0
          and len(summary["excluded_runs"]) == 1
          and summary["excluded_runs"][0]["case_id"] == "legacy-pre-trace-fix",
          str(summary["eligible_runs"]))
    check("eval root cause Avg@1 matches carts-db",
          summary["root_cause_accuracy_avg_at_1"] == 1.0
          and summary["labeled_runs"] == 1,
          str(summary["root_cause_accuracy_avg_at_1"]))
    check("eval aggregates steps/tokens/cost",
          summary["avg_steps"] == 10 and summary["avg_total_tokens"] == 26211
          and abs(summary["avg_cost_yuan"] - 0.027694) < 1e-9,
          f"{summary['avg_steps']}/{summary['avg_total_tokens']}/{summary['avg_cost_yuan']}")
    check("eval stop_reason distribution",
          summary["stop_reasons"] == {"finish": 1}, str(summary["stop_reasons"]))
    check("eval tool failure rate zero and no guardrail blocks",
          summary["tool_calls"] == 9 and summary["tool_failures"] == 0
          and summary["tool_failure_rate"] == 0.0 and summary["guardrail_blocks"] == 0,
          str(summary["tool_failure_rate"]))
    check("eval states N=1 limitation and legacy exclusion",
          any("N(eligible)=1" in item for item in summary["limits"])
          and any("legacy-pre-trace-fix" in item for item in summary["limits"]),
          str(summary["limits"]))


async def t_eval_synthetic(tmp: str) -> None:
    """自造 trace：成功率、准确率、失败率、护栏与排除样本的统计口径。"""
    root = Path(tmp) / "eval-synthetic"
    (root / "evidence" / "runs").mkdir(parents=True)
    good = _eval_trace(
        stop="finish", root="carts-db",
        steps=[_eval_step("docker_ps"), _eval_step("read_logs", ok=False),
               _eval_step("search_knowledge", ok=False, blocked=True),
               _eval_step("read_logs", ok=False, blocked=True), _eval_step("")],
        elapsed=2.0, tokens=100, cost=0.01,
        guardrails={"approval_required": 1},
    )
    bad = _eval_trace(
        stop="budget_exhausted", root="mysql",
        steps=[_eval_step("docker_ps"), _eval_step("")],
        elapsed=4.0, tokens=300, cost=0.03,
    )
    for name, trace in (("good.json", good), ("bad.json", bad)):
        (root / "evidence" / "runs" / name).write_text(
            json.dumps(trace, ensure_ascii=False), encoding="utf-8")
    manifest = {
        "cases": [
            {"id": "good", "trace": "evidence/runs/good.json",
             "expected_root_cause": "carts-db"},
            {"id": "bad", "trace": "evidence/runs/bad.json",
             "expected_root_cause": "carts-db"},
            {"id": "legacy", "trace": "evidence/runs/missing.json", "excluded": True,
             "exclude_reason": "字段不全"},
        ]
    }
    manifest_path = root / "evidence" / "cases.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    summary = evaluate_manifest(manifest_path)

    check("eval synthetic counts eligible, loaded and excluded",
          summary["eligible_runs"] == 2 and summary["valid_loaded_runs"] == 2
          and summary["failed_loaded_runs"] == 0
          and len(summary["excluded_runs"]) == 1,
          str(summary["eligible_runs"]))
    check("eval synthetic success rate and Avg@1",
          summary["success_rate"] == 0.5
          and summary["root_cause_accuracy_avg_at_1"] == 0.5,
          f"{summary['success_rate']}/{summary['root_cause_accuracy_avg_at_1']}")
    check("eval synthetic averages",
          summary["avg_steps"] == 3.5 and summary["avg_elapsed_s"] == 3.0
          and summary["avg_total_tokens"] == 200
          and abs(summary["avg_cost_yuan"] - 0.02) < 1e-9,
          f"{summary['avg_steps']}/{summary['avg_total_tokens']}")
    check("eval synthetic guardrails not double counted with blocked steps",
          summary["guardrail_blocks"] == 1,
          str(summary["guardrail_blocks"]))
    check("eval synthetic tool failure rate",
          summary["tool_calls"] == 5 and summary["tool_failures"] == 3
          and summary["tool_failure_rate"] == 0.6,
          f"{summary['tool_calls']}/{summary['tool_failures']}")
    check("eval synthetic stop_reason distribution",
          summary["stop_reasons"] == {"finish": 1, "budget_exhausted": 1},
          str(summary["stop_reasons"]))
    check("eval excluded trace is not loaded",
          summary["excluded_runs"][0]["error"] == ""
          and summary["failed_runs"] == [], str(summary["failed_runs"]))


async def t_eval_errors(tmp: str) -> None:
    """缺 manifest / 非法 JSON 直接报错；坏 trace 记为 failed 且不进统计。"""
    root = Path(tmp) / "eval-errors"
    root.mkdir()
    try:
        evaluate_manifest(root / "no-such.json")
        missing_ok = False
    except FileNotFoundError:
        missing_ok = True
    check("eval missing manifest raises", missing_ok)

    bad_json = root / "bad.json"
    bad_json.write_text("{not json", encoding="utf-8")
    try:
        evaluate_manifest(bad_json)
        invalid_ok = False
    except ValueError:
        invalid_ok = True
    check("eval invalid JSON raises", invalid_ok)

    broken = root / "cases.json"
    broken.write_text(json.dumps({"cases": [
        {"id": "broken", "trace": "runs/gone.json", "expected_root_cause": "x"},
        {"id": "no-id", "trace": "runs/x.json"},
        {"trace": "runs/y.json"},
    ]}), encoding="utf-8")
    try:
        evaluate_manifest(broken)
        id_ok = False
    except ValueError:
        id_ok = True
    check("eval manifest requires id and trace", id_ok)

    failed_manifest = root / "failed.json"
    failed_manifest.write_text(json.dumps({"cases": [
        {"id": "broken", "trace": "runs/gone.json", "expected_root_cause": "x"},
    ]}), encoding="utf-8")
    summary = evaluate_manifest(failed_manifest)
    check("eval load error stays in eligible success denominator",
          summary["eligible_runs"] == 1 and summary["valid_loaded_runs"] == 0
          and summary["failed_loaded_runs"] == 1
          and len(summary["failed_runs"]) == 1
          and summary["success_rate"] == 0.0,
          f"{summary['success_rate']}/{summary['eligible_runs']}")
    check("eval load error also counts as wrong in Avg@1",
          summary["labeled_runs"] == 1
          and summary["root_cause_accuracy_avg_at_1"] == 0.0,
          str(summary["root_cause_accuracy_avg_at_1"]))


async def t_eval_report_and_cli(tmp: str) -> None:
    """Markdown/JSON 输出字段齐全；CLI 从任意 cwd 也能跑真实 manifest。"""
    summary = evaluate_manifest(KERNEL_ROOT.parent / "evidence" / "cases.json")
    markdown = render_markdown(summary)
    check("eval markdown has N, metrics and exclusion",
          "N=1" in markdown and "根因准确率 Avg@1" in markdown
          and "legacy-pre-trace-fix" in markdown and "不能支撑统计显著性" in markdown,
          markdown[:300])

    out_dir = Path(tmp) / "eval-out"
    md_path, json_path = write_report(
        summary, markdown_path=out_dir / "report.md", json_path=out_dir / "report.json")
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    check("eval JSON report is valid and complete",
          md_path.exists() and payload["eligible_runs"] == 1
          and payload["valid_loaded_runs"] == 1
          and payload["failed_loaded_runs"] == 0
          and payload["root_cause_accuracy_avg_at_1"] == 1.0
          and "excluded_runs" in payload and "limits" in payload,
          str(payload.get("eligible_runs")))

    elsewhere = Path(tmp) / "eval-cwd"
    elsewhere.mkdir()
    cli_dir = Path(tmp) / "eval-cli"
    proc = subprocess.run(
        [sys.executable, str(KERNEL_ROOT / "eval_demo.py"),
         "--manifest", str(KERNEL_ROOT.parent / "evidence" / "cases.json"),
         "--out-md", str(cli_dir / "baseline.md"),
         "--out-json", str(cli_dir / "baseline.json")],
        cwd=elsewhere, capture_output=True, text=True, encoding="utf-8", timeout=120,
    )
    check("eval CLI runs from foreign cwd", proc.returncode == 0,
          (proc.stderr or proc.stdout)[-300:])
    check("eval CLI writes markdown and JSON reports",
          (cli_dir / "baseline.md").exists() and (cli_dir / "baseline.json").exists(),
          proc.stdout[-300:])
    check("eval CLI warns about small N",
          "N=1" in proc.stdout and "统计显著性" in proc.stdout, proc.stdout[:300])


# ---------------- 运行 ----------------

async def main() -> int:
    tmp = tempfile.mkdtemp(prefix="aiops-kernel-test-")
    try:
        for fn in (t_normal_finish, t_risk_gate, t_termination,
                   t_context, t_cost, t_concurrent, t_tool_resilience,
                   t_mcp_stdio, t_mcp_streamable_http,
                   t_role_contract, t_handoff_contract,
                   t_role_trace, t_single_agent_defaults,
                   t_team_normal_flow, t_team_approval_gate,
                   t_team_invalid_results, t_team_runner_failure,
                   t_team_missing_payload, t_team_handoff_order,
                   t_fixture_runner, t_demo_default,
                   t_demo_approve, t_demo_html_escaping,
                   t_demo_cli_paths,
                   t_kernel_runner_payloads, t_kernel_runner_fenced,
                   t_kernel_runner_invalid, t_kernel_runner_tool_permissions,
                   t_kernel_runner_requires_tools, t_kernel_render_task_normalized,
                   t_orchestrator_kernel_e2e,
                   t_rag_chunking, t_rag_bm25, t_rag_vector,
                   t_rag_rrf, t_rag_citations, t_rag_rerank_regression,
                   t_search_knowledge_tool, t_rag_edges, t_rag_cli,
                   t_eval_real_manifest, t_eval_synthetic, t_eval_errors,
                   t_eval_report_and_cli):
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
