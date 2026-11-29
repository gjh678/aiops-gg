"""容器工具：查容器状态、拉容器日志。

通过 docker CLI 调用（而不是 docker SDK），原因：
- 容器内只要挂载 /var/run/docker.sock 就能用，零额外依赖；
- 命令行为透明，出问题时能直接复现同一条命令。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from tools.base import BaseTool, ToolResult


async def _run_cmd(args: list[str], timeout_s: float = 20.0) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        raise TimeoutError(f"命令超时（{timeout_s}s）: {' '.join(args)}")
    return proc.returncode or 0, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")


class ListContainersTool(BaseTool):
    name = "list_containers"
    description = "列出当前主机上的容器及其状态、镜像、端口，用于判断服务是否在运行、是否反复重启。"
    parameters = {
        "type": "object",
        "properties": {
            "include_stopped": {
                "type": "boolean",
                "description": "是否包含已退出的容器，默认 false",
                "default": False,
            }
        },
        "required": [],
    }

    async def _run(self, include_stopped: bool = False) -> ToolResult:
        cmd = ["docker", "ps", "--format", "{{json .}}"]
        if include_stopped:
            cmd.insert(2, "-a")

        code, out, err = await _run_cmd(cmd)
        if code != 0:
            return ToolResult(ok=False, error=f"docker ps 失败: {err.strip()[:300]}")

        rows: list[dict[str, Any]] = []
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            rows.append(
                {
                    "name": item.get("Names"),
                    "state": item.get("State"),
                    "status": item.get("Status"),
                    "image": item.get("Image"),
                    "ports": item.get("Ports"),
                }
            )

        not_running = [r for r in rows if r["state"] != "running"]
        return ToolResult(
            ok=True,
            data={
                "total": len(rows),
                "not_running": len(not_running),
                "not_running_names": [str(r["name"]) for r in not_running],
                "containers": rows,
            },
        )


class GetContainerLogsTool(BaseTool):
    name = "get_container_logs"
    description = "获取指定容器的最近日志，用于定位异常堆栈、连接失败、超时等线索。"
    parameters = {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "容器名或 ID"},
            "tail": {
                "type": "integer",
                "description": "取最后多少行，默认 100",
                "default": 100,
                "minimum": 1,
                "maximum": 2000,
            },
            "since": {"type": "string", "description": "起始时间，如 10m、1h（可选）"},
        },
        "required": ["name"],
    }

    def __init__(self, max_chars: int = 8000) -> None:
        self.max_chars = max_chars

    async def _run(self, name: str, tail: int = 100, since: str | None = None) -> ToolResult:
        cmd = ["docker", "logs", "--tail", str(tail)]
        if since:
            cmd += ["--since", since]
        cmd.append(name)

        code, out, err = await _run_cmd(cmd)
        # docker logs 会把容器 stderr 也写到 err，两者都算日志内容
        text = (out + err).strip()
        if code != 0 and not text:
            return ToolResult(ok=False, error=f"docker logs 失败: {err.strip()[:300]}")

        truncated = len(text) > self.max_chars
        if truncated:
            text = text[-self.max_chars :]

        lines = text.splitlines()
        error_lines = [ln for ln in lines if any(k in ln.lower() for k in ("error", "exception", "fatal", "panic", "refused"))]

        return ToolResult(
            ok=True,
            data={
                "container": name,
                "lines": len(lines),
                "error_like_lines": len(error_lines),
                "sample_errors": error_lines[-5:],
                "log_tail": text,
            },
            truncated=truncated,
            meta={"chars": len(text)},
        )
