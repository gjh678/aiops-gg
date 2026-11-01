"""命令行诊断入口。

用法：
    .venv/Scripts/python.exe scripts/diagnose.py "主机 CPU 持续 90% 以上，请诊断"
    .venv/Scripts/python.exe scripts/diagnose.py --max-steps 6 "..."
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import ReactAgent  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.logging import setup_logging  # noqa: E402
from llm.registry import build_client  # noqa: E402
from tools import build_default_registry  # noqa: E402


async def run(query: str, max_steps: int) -> int:
    settings = get_settings()
    if not settings.llm_api_key:
        print("[x] 未配置 LLM_API_KEY，请检查 .env", file=sys.stderr)
        return 2

    setup_logging(level="WARNING")
    print(f"[i] provider={settings.llm_provider} model={settings.llm_model} "
          f"base_url={settings.llm_base_url}", flush=True)

    client = build_client(settings)
    agent = ReactAgent(client, build_default_registry(), max_steps=max_steps)

    def on_step(step):
        obs = (step.observation_summary or "").replace("\n", " ")[:110]
        print(f"  [{step.index}] {step.action or 'final'} -> {obs}", flush=True)

    agent.on_step = on_step
    print(f"[i] 开始诊断：{query}", flush=True)

    result = await agent.run(query)

    print("\n===== 结果 =====")
    print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))

    out = Path(__file__).resolve().parents[1] / "artifacts" / f"run_{result.run_id}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n[i] 已保存 {out}")

    ledger = client.ledger.snapshot()
    print(f"[i] 账本：{ledger.calls} 次调用 / {ledger.prompt_tokens + ledger.completion_tokens} tokens "
          f"/ ${ledger.total_usd:.6f}")
    return 0 if result.status == "answered" else 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("query", nargs="?", default="监控告警：主机 CPU 持续 90% 以上，请诊断根因")
    parser.add_argument("--max-steps", type=int, default=8)
    args = parser.parse_args()
    return asyncio.run(run(args.query, args.max_steps))


if __name__ == "__main__":
    raise SystemExit(main())
