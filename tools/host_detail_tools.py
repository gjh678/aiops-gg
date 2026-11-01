"""主机明细工具：内存构成、磁盘占用。

为什么需要（评测里被逼出来的）：
- 只有总的内存使用率，agent 只能说到"内存不足"，分不清是进程泄漏、页缓存还是 tmpfs；
- 只有磁盘使用率，agent 只能说到"磁盘涨了"，说不出是哪个目录 / 文件。
- 5 个案例里 002、003 就卡在这一层，方向对但归因不到位。

两个工具都只读。
"""

from __future__ import annotations

import asyncio
from typing import Any

from tools.base import BaseTool, ToolResult

_UNITS = {"B": 1, "K": 1024, "M": 1024**2, "G": 1024**3, "T": 1024**4, "P": 1024**5}


def parse_size(text: str) -> int:
    """把 `1.2G` / `512M` / `4096` 统一成字节数。"""
    text = text.strip()
    if not text:
        return 0
    try:
        return int(text)
    except ValueError:
        pass
    unit = text[-1].upper()
    if unit in _UNITS:
        try:
            return int(float(text[:-1]) * _UNITS[unit])
        except ValueError:
            return 0
    return 0


async def _run(args: list[str], timeout_s: float = 20.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
    except asyncio.TimeoutError:
        proc.kill()
        return 124, "timeout"
    return proc.returncode or 0, (out + err).decode("utf-8", "replace")


class CheckDiskUsageTool(BaseTool):
    name = "check_disk_usage"
    description = (
        "查看磁盘使用率，并列出占用最大的目录（以及 /tmp、/var/log、/dev/shm 这些常见写入点）。"
        "当磁盘使用率异常时，用它把'磁盘涨了'定位到具体路径。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "要检查的路径，默认 /", "default": "/"},
            "top_n": {
                "type": "integer",
                "description": "返回多少个占用最大的目录，默认 8",
                "default": 8,
                "minimum": 3,
                "maximum": 20,
            },
        },
        "required": [],
    }

    async def _run(self, path: str = "/", top_n: int = 8) -> ToolResult:
        # 1) 挂载点使用率
        df_rc, df_out = await _run(["df", "-h", path])
        mounts = []
        if df_rc == 0:
            for line in df_out.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 6:
                    mounts.append(
                        {
                            "filesystem": parts[0],
                            "size": parts[1],
                            "used": parts[2],
                            "avail": parts[3],
                            "use_percent": parts[4],
                            "mount": parts[5],
                        }
                    )

        # 2) 一级子目录占用（-x 不跨文件系统，-d1 只到第一层）
        du_rc, du_out = await _run(["du", "-xhd1", path], timeout_s=25.0)
        dirs = []
        if du_rc == 0:
            for line in du_out.splitlines():
                parts = line.split("\t")
                if len(parts) != 2:
                    continue
                size_b, dir_path = parse_size(parts[0]), parts[1]
                if dir_path.rstrip("/") == path.rstrip("/"):
                    continue
                dirs.append({"path": dir_path, "bytes": size_b, "size": parts[0]})
        dirs.sort(key=lambda d: d["bytes"], reverse=True)

        # 3) 常见"偷偷长胖"的位置
        hotspots = []
        for p in ("/tmp", "/var/log", "/var/lib/docker", "/dev/shm"):
            rc, out = await _run(["du", "-xsh", p], timeout_s=15.0)
            if rc == 0 and out.strip():
                parts = out.split("\t")
                if len(parts) == 2:
                    hotspots.append({"path": p, "size": parts[0], "bytes": parse_size(parts[0])})

        top = dirs[:top_n]
        return ToolResult(
            ok=True,
            data={
                "path": path,
                "mounts": mounts,
                "top_dirs": top,
                "hotspots": sorted(hotspots, key=lambda h: h["bytes"], reverse=True),
                "du_truncated": du_rc == 124,
            },
        )


class MemoryDetailTool(BaseTool):
    name = "memory_detail"
    description = (
        "解析内存构成：匿名页（进程真实占用）、页缓存、共享内存/tmpfs、Slab、Swap。"
        "用于区分'进程内存泄漏'、'页缓存堆积'和'tmpfs 占满'——只看总使用率分不出来。"
    )
    parameters = {"type": "object", "properties": {}, "required": []}

    async def _run(self) -> ToolResult:
        rc, out = await _run(["cat", "/proc/meminfo"])
        if rc != 0:
            return ToolResult(ok=False, error="无法读取 /proc/meminfo")

        raw: dict[str, int] = {}
        for line in out.splitlines():
            if ":" not in line:
                continue
            key, val = line.split(":", 1)
            num = val.strip().split()[0] if val.strip() else "0"
            try:
                raw[key.strip()] = int(num)
            except ValueError:
                raw[key.strip()] = 0

        def mb(key: str) -> float:
            return round(raw.get(key, 0) / 1024, 1)

        total = mb("MemTotal")
        available = mb("MemAvailable")
        used_pct = round((1 - available / total) * 100, 1) if total else 0.0

        # tmpfs 占用（shmem 就是 tmpfs/共享内存，是"看起来像泄漏"的常见元凶）
        shm_rc, shm_out = await _run(["df", "-h", "/dev/shm"])
        shm = {}
        if shm_rc == 0:
            lines = shm_out.strip().splitlines()
            if len(lines) >= 2:
                parts = lines[-1].split()
                if len(parts) >= 6:
                    shm = {
                        "total": parts[1],
                        "used": parts[2],
                        "avail": parts[3],
                        "use_percent": parts[4],
                    }

        breakdown = {
            "anon_mb": mb("AnonPages"),
            "file_cache_mb": mb("Cached"),
            "shmem_tmpfs_mb": mb("Shmem"),
            "buffers_mb": mb("Buffers"),
            "slab_mb": mb("Slab"),
            "swap_used_mb": round((raw.get("SwapTotal", 0) - raw.get("SwapFree", 0)) / 1024, 1),
        }

        # 给一个"谁占得多"的初判，减少模型乱猜
        dominant = max(breakdown, key=lambda k: breakdown[k] if k != "swap_used_mb" else -1)

        return ToolResult(
            ok=True,
            data={
                "total_mb": total,
                "available_mb": available,
                "used_percent": used_pct,
                "breakdown": breakdown,
                "dominant_consumer": dominant,
                "dev_shm": shm,
                "hint": (
                    "shmem_tmpfs_mb 大 → 是 tmpfs/共享内存占用，不是进程泄漏；"
                    "anon_mb 大 → 是真实进程占用；file_cache_mb 大 → 是页缓存，可回收，不算紧张"
                ),
            },
        )
