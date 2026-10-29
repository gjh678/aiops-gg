# -*- coding: utf-8 -*-
"""运维工具集（第一批）。

从已有的 `aiops_multiagent.py` 迁移而来——那边已经验证过这些命令在这套环境上可用。
区别只有一处：**这里每个工具都带显式风险等级**，由注册表在调用点强制。

工具参数用 Pydantic 定义，顺带拿到参数校验——这正是「工具调用参数错误率」
这个指标的数据来源。
"""
from __future__ import annotations

import json
import shlex
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from pydantic import BaseModel, Field

from ..config import Settings
from ..rag import HybridRetriever
from .registry import RetryableToolError, Risk, Tool, ToolExecutionError

KB_ROOT = Path(__file__).resolve().parents[3] / "ops" / "kb"


# ---------------- 连接层 ----------------

def _make_ssh(settings: Settings):
    def _ssh(cmd: str, timeout: int | None = None) -> str:
        try:
            r = subprocess.run(
                [
                    "ssh",
                    "-o", "BatchMode=yes",
                    "-o", "ConnectTimeout=10",
                    settings.ssh_host,
                    cmd,
                ],
                capture_output=True,
                text=True,
                timeout=timeout or settings.ssh_timeout_s,
            )
            return (r.stdout + r.stderr).strip()
        except subprocess.TimeoutExpired as e:
            raise RetryableToolError("SSH 命令超时") from e
        except OSError as e:
            raise RetryableToolError(f"SSH 执行失败: {e}") from e

        output = (r.stdout + r.stderr).strip()
        if r.returncode != 0:
            detail = output[-800:] if output else "(无输出)"
            raise RetryableToolError(f"SSH 远端命令失败（exit={r.returncode}）: {detail}")
        return output

    return _ssh


# ---------------- 参数契约 ----------------

class PromQuery(BaseModel):
    query: str = Field(..., description='PromQL 表达式，例如 count(up)')


class ContainerName(BaseModel):
    container: str = Field(
        ...,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$",
        description='容器名，例如 sockshop-carts-1',
    )


class LogQuery(BaseModel):
    container: str = Field(
        ...,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$",
        description='容器名',
    )
    tail: int = Field(50, ge=1, le=2000, description='读取最后多少行')


class Endpoint(BaseModel):
    path: str = Field(
        ...,
        pattern=r"^/[A-Za-z0-9_./?=&%:+~-]*$",
        description='接口路径，例如 /cart',
    )


class KnowledgeQuery(BaseModel):
    query: str = Field(..., min_length=1, max_length=500, description="检索问题")
    top_k: int = Field(5, ge=1, le=20, description="返回条数")


class NoArgs(BaseModel):
    pass


# ---------------- 工具工厂 ----------------

def build_ops_tools(settings: Settings) -> list[Tool]:
    """构建运维工具集。风险和描述一起写在这里，改护栏只改这一处。"""
    _ssh = _make_ssh(settings)
    settings = settings  # 闭包捕获

    def query_prometheus(query: str) -> str:
        url = f"{settings.prom_url}/api/v1/query?query=" + urllib.parse.quote(query)
        try:
            with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310
                return resp.read().decode("utf-8")
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504):
                raise RetryableToolError(f"Prometheus HTTP {e.code}") from e
            raise ToolExecutionError(f"Prometheus HTTP {e.code}: {e.reason}") from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise RetryableToolError(f"Prometheus 查询失败: {e}") from e

    def docker_ps() -> str:
        return _ssh('docker ps -a --format "{{.Names}}\t{{.Status}}"')

    def read_logs(container: str, tail: int = 50) -> str:
        return _ssh(f"docker logs --tail {int(tail)} {shlex.quote(container)}")

    def curl_endpoint(path: str) -> str:
        url = shlex.quote(f"http://localhost{path}")
        return _ssh(f'curl -s -o /dev/null -w "%{{http_code}}" {url}')

    def search_knowledge(query: str, top_k: int = 5) -> str:
        if not KB_ROOT.is_dir():
            raise ToolExecutionError(f"知识库目录不存在: {KB_ROOT}")
        hits = HybridRetriever.from_dir(KB_ROOT).search(query, top_k=top_k)
        results = [
            {
                "doc_id": hit.chunk.doc_id,
                "title": hit.chunk.title,
                "section": hit.chunk.section,
                "score": round(hit.score, 6),
                "source": hit.chunk.source_path,
                "excerpt": " ".join(hit.chunk.text.split())[:200],
                "citation": hit.citation,
            }
            for hit in hits
        ]
        return json.dumps(results, ensure_ascii=False)

    def docker_restart(container: str) -> str:
        return _ssh(f"docker restart {shlex.quote(container)}")

    return [
        Tool(
            name="query_prometheus",
            description="查询 Prometheus 指标（CPU/内存等）。参数为 PromQL 表达式。",
            params=PromQuery,
            fn=query_prometheus,
            risk=Risk.READONLY,
            tags=["metric"],
            idempotent=True,
            timeout_s=settings.tool_timeout_s,
        ),
        Tool(
            name="docker_ps",
            description="列出服务器上所有容器及其状态（对应 docker ps -a）。",
            params=NoArgs,
            fn=docker_ps,
            risk=Risk.READONLY,
            tags=["container"],
            idempotent=True,
            timeout_s=settings.tool_timeout_s,
        ),
        Tool(
            name="read_logs",
            description="读取指定容器的最近日志。排查应用报错、连接失败、容器重启时使用。",
            params=LogQuery,
            fn=read_logs,
            risk=Risk.READONLY,
            tags=["log"],
            idempotent=True,
            timeout_s=settings.tool_timeout_s,
        ),
        Tool(
            name="curl_endpoint",
            description="请求一个 HTTP 接口并返回状态码，用于确认『什么功能坏了』。",
            params=Endpoint,
            fn=curl_endpoint,
            risk=Risk.READONLY,
            tags=["symptom"],
            idempotent=True,
            timeout_s=settings.tool_timeout_s,
        ),
        Tool(
            name="search_knowledge",
            description="检索本地历史工单知识库，返回带引用的相似案例。排查前先查是否有同类处置经验。",
            params=KnowledgeQuery,
            fn=search_knowledge,
            risk=Risk.READONLY,
            tags=["knowledge"],
            idempotent=True,
            timeout_s=settings.tool_timeout_s,
        ),
        Tool(
            name="docker_restart",
            description="【写操作】重启容器。会中断服务，必须人工审批，内核不会替你执行。",
            params=ContainerName,
            fn=docker_restart,
            risk=Risk.APPROVAL,
            tags=["remediation"],
            idempotent=False,
            timeout_s=settings.tool_timeout_s,
        ),
    ]
