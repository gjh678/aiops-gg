"""主机进程工具。

为什么必须有：
- 主机 CPU 100% 只是现象，"哪个进程在吃"才是根因；
- 没有这个工具，agent 只能猜"某个服务"，评测里就会看到它把锅甩给 Prometheus。

只读：只列进程，不做 kill 之类操作。
"""

from __future__ import annotations

import asyncio
import time

from tools.base import BaseTool, ToolResult

# 排除的内核线程与噪声进程，避免刷屏
_NOISE = {"kworker", "ksoftirqd", "migration", "rcu_sched", "rcu_gp", "watchdog", "kswapd"}


async def _ps(sort_key: str, limit: int, timeout_s: float = 10.0) -> list[str]:
    # --sort=-%cpu 是 GNU ps 的写法（Ubuntu / Debian / RHEL 都支持）
    cmd = ["ps", "-eo", "pid,pcpu,pmem,etime,comm,args", f"--sort=-{sort_key}"]
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        raise TimeoutError("ps 执行超时")
    if proc.returncode != 0:
        raise RuntimeError(stderr.decode("utf-8", "replace")[:200])
    return stdout.decode("utf-8", "replace").splitlines()


class ListProcessesTool(BaseTool):
    name = "list_processes"
    description = (
        "按 CPU 或内存占用排序列出主机进程，用于把'资源被打满'定位到具体进程。"
        "当主机 CPU/内存指标异常、但不知道是谁造成的时候，优先用它。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "sort_by": {
                "type": "string",
                "enum": ["cpu", "mem"],
                "description": "排序依据，默认 cpu",
                "default": "cpu",
            },
            "limit": {
                "type": "integer",
                "description": "返回前多少个进程，默认 8",
                "default": 8,
                "minimum": 1,
                "maximum": 20,
            },
        },
        "required": [],
    }

    async def _run(self, sort_by: str = "cpu", limit: int = 8) -> ToolResult:
        sort_key = "%cpu" if sort_by == "cpu" else "%mem"
        lines = await _ps(sort_key, limit)
        if not lines:
            return ToolResult(ok=True, data={"processes": [], "note": "ps 无输出"})

        rows = []
        for line in lines[1 : limit + 3]:
            parts = line.split(None, 5)
            if len(parts) < 5:
                continue
            pid, pcpu, pmem, etime, comm = parts[0], parts[1], parts[2], parts[3], parts[4]
            args = parts[5] if len(parts) > 5 else ""
            if any(comm.startswith(n) for n in _NOISE):
                continue
            try:
                cpu = float(pcpu)
            except ValueError:
                continue
            if cpu < 0.5 and sort_by == "cpu":
                continue  # CPU 排序下过滤掉零占用的行
            rows.append(
                {
                    "pid": int(pid),
                    "cpu_percent": cpu,
                    "mem_percent": float(pmem),
                    "uptime": etime,
                    "name": comm,
                    "cmd": args[:160],
                }
            )
            if len(rows) >= limit:
                break

        return ToolResult(
            ok=True,
            data={
                "sorted_by": sort_by,
                "count": len(rows),
                "processes": rows,
                "ts": int(time.time()),
            },
        )
