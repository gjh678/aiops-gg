# -*- coding: utf-8 -*-
"""跑一次真实诊断。

用法：
    # 先看接线对不对（不调模型、不联网、不碰服务器）
    .venv/Scripts/python kernel/demo.py --check

    # 真跑一次（需要 DEEPSEEK_API_KEY，且能连上被观测系统）
    .venv/Scripts/python kernel/demo.py
    .venv/Scripts/python kernel/demo.py --alert "订单服务响应变慢，/orders 超时"

产物：
    data/traces/<trace_id>.json   完整决策轨迹（thought / action / observation / 成本 / 护栏）
    data/raw/<trace_id>/*.txt     工具原始输出（日志全文等，不进上下文）
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from aiops.config import Settings              # noqa: E402
from aiops.llm import LLMClient                # noqa: E402
from aiops.loop import Kernel                  # noqa: E402
from aiops.tools import ToolRegistry, build_ops_tools  # noqa: E402

DEFAULT_ALERT = "用户反馈购物车打不开，接口 /cart 返回 500"


def build_registry(settings: Settings) -> ToolRegistry:
    """只装工具——不需要 API Key，所以 --check 能在没密钥时跑。"""
    return ToolRegistry(
        build_ops_tools(settings),
        max_retries=settings.tool_max_retries,
        retry_backoff_s=settings.tool_retry_backoff_s,
        default_timeout_s=settings.tool_timeout_s,
    )


def build_kernel(settings: Settings, registry: ToolRegistry) -> Kernel:
    llm = LLMClient(
        model=settings.model,
        base_url=settings.base_url,
        api_key=settings.api_key,
        temperature=settings.temperature,
    )
    return Kernel(settings, llm, registry)


async def run_check(settings: Settings) -> int:
    """接线自检：不调模型、不联网、不碰服务器。"""
    registry = build_registry(settings)

    print("=== 配置 ===")
    print(f"  model        : {settings.model}")
    print(f"  base_url     : {settings.base_url}")
    print(f"  api_key      : {'set (' + str(len(settings.api_key)) + ' chars)' if settings.api_key else 'MISSING'}")
    print(f"  max_steps    : {settings.max_steps}")
    print(f"  data_dir     : {settings.data_dir}")
    print(f"  ssh_host     : {settings.ssh_host}")

    print("\n=== 工具与风险等级（护栏）===")
    for t in build_ops_tools(settings):
        print(f"  [{t.risk.value:9}] {t.name:18} {t.description.splitlines()[0][:44]}")

    print("\n=== 发给模型的工具 schema ===")
    for s in registry.schemas():
        fn = s["function"]
        params = ", ".join(fn["parameters"].get("properties", {})) or "-"
        print(f"  {fn['name']:18} ({params})")

    ok = bool(settings.api_key)
    print(f"\n结论：接线{'正常' if ok else '缺 API Key（导出 DEEPSEEK_API_KEY 后重试）'}")
    return 0 if ok else 1


async def run_once(settings: Settings, alert: str) -> int:
    registry = build_registry(settings)
    kernel = build_kernel(settings, registry)
    print(f"告警：{alert}\n诊断中……\n")

    result = await kernel.run(alert)

    print("=" * 62)
    print(f"终止原因 : {result.stop_reason.value}"
          f"{'（正常收敛）' if result.ok else '（被闸门拦下）'}")
    print(f"根因     : {result.root_cause or '—'}")
    print(f"步数     : {result.steps}")
    print(f"耗时     : {result.elapsed_s}s")
    print(f"成本     : {result.cost['cost_yuan']} 元"
          f" / {result.cost['total_tokens']} tokens"
          f" / {result.cost['calls']} 次调用")
    if result.guardrails:
        print(f"护栏事件 : {result.guardrails}")
    print("=" * 62)
    print(result.answer)
    print("=" * 62)
    print(f"trace    : {result.trace_path}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="AIOps 智能体内核 · 单次诊断")
    ap.add_argument("--alert", default=DEFAULT_ALERT, help="告警文本")
    ap.add_argument("--check", action="store_true", help="只做接线自检，不调模型")
    args = ap.parse_args()

    settings = Settings.from_env()
    if args.check:
        return asyncio.run(run_check(settings))

    if not settings.api_key:
        print("缺少 DEEPSEEK_API_KEY。先跑 --check 看接线，或导出密钥后重试。")
        return 1

    try:
        return asyncio.run(run_once(settings, args.alert))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
