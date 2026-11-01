"""W3 冒烟脚本：用真实 Prometheus 数据验证工具层。

用法：
    .venv/Scripts/python.exe scripts/smoke_w3.py
前置：本机已建立到服务器的 SSH 隧道（-L 9090:127.0.0.1:9090）
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

# 允许直接以 scripts/xxx.py 方式运行
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import build_default_registry  # noqa: E402

CASES: list[tuple[str, dict]] = [
    ("get_targets", {}),
    ("query_metrics", {"promql": '100-(avg(rate(node_cpu_seconds_total{mode="idle"}[2m]))*100)'}),
    ("query_metrics", {"promql": "node_memory_MemAvailable_bytes/node_memory_MemTotal_bytes*100"}),
    ("query_metrics", {"promql": 'node_filesystem_avail_bytes{fstype!~"tmpfs|overlay"}/node_filesystem_size_bytes*100'}),
    ("get_alerts", {}),
    ("list_containers", {"include_stopped": False}),
]


async def main() -> None:
    registry = build_default_registry()
    ok_count = 0
    for name, args in CASES:
        result = await registry.call(name, args)
        ok_count += int(result.ok)
        print(f"\n===== {name} ({result.latency_ms:.0f}ms) =====")
        payload = json.dumps(result.to_dict(), ensure_ascii=False, indent=2)
        print(payload[:1200])
    print(f"\n>>> {ok_count}/{len(CASES)} 个工具返回成功")


if __name__ == "__main__":
    asyncio.run(main())
