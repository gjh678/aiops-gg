"""W4 集成冒烟：真实工具 + 真实内核循环。

模型部分用脚本化替身（因为本机还没配 API Key），
其余全部是真的：真的 Prometheus、真的工具注册表、真的 ReAct 循环与终止条件。

配好 .env 里的 LLM_API_KEY 后，把 ScriptedLLM 换成 registry.build_client() 就是完整链路。

用法：
    .venv/Scripts/python.exe scripts/smoke_w4.py
前置：SSH 隧道已建立（-L 9090:127.0.0.1:9090）
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent import ReactAgent  # noqa: E402
from llm.base import Completion, Usage  # noqa: E402
from tools import build_default_registry  # noqa: E402


class ScriptedLLM:
    """模拟一个守纪律的值班工程师：先看告警 → 再看 CPU → 下结论。"""

    model = "scripted-demo"

    def __init__(self) -> None:
        self.i = 0

    async def chat(self, messages, *, tools=None, **kwargs) -> Completion:
        self.i += 1
        if self.i == 1:
            return self._call("get_alerts", {})
        if self.i == 2:
            return self._call(
                "query_metrics",
                {"promql": '100-(avg(rate(node_cpu_seconds_total{mode="idle"}[2m]))*100)'},
            )
        if self.i == 3:
            return self._call(
                "query_metrics",
                {"promql": "node_memory_MemAvailable_bytes/node_memory_MemTotal_bytes*100"},
            )
        return Completion(
            text=json.dumps(
                {
                    "root_cause": "主机资源整体正常，当前无 firing 告警",
                    "confidence": 0.75,
                    "evidence": [
                        "get_alerts 返回 0 条 firing 告警",
                        "CPU 使用率低于 10%",
                        "内存可用率高于 30%",
                    ],
                    "suggested_action": "无需处置，继续观察",
                    "risk": "low",
                },
                ensure_ascii=False,
            ),
            model=self.model,
            usage=Usage(prompt_tokens=800, completion_tokens=120, total_tokens=920),
            cost_usd=0.0002,
        )

    def _call(self, name: str, args: dict) -> Completion:
        return Completion(
            text=f"需要先查 {name}",
            model=self.model,
            usage=Usage(prompt_tokens=300, completion_tokens=40, total_tokens=340),
            tool_calls=[
                {
                    "id": f"call_{self.i}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }
            ],
            cost_usd=0.00005,
        )


async def main() -> None:
    agent = ReactAgent(ScriptedLLM(), build_default_registry(), max_steps=8)

    def on_step(step):
        print(f"  step {step.index}: {step.action} -> {step.observation_summary[:90]}")

    agent.on_step = on_step
    result = await agent.run("监控告警：node-exporter 所在主机疑似资源异常，请诊断")

    print("\n===== 运行结果 =====")
    payload = result.to_dict()
    print(json.dumps(payload, ensure_ascii=False, indent=2)[:2200])

    # 落盘一份，供 viewer.html 直接加载/粘贴
    out = Path(__file__).resolve().parents[1] / "artifacts" / "sample_run.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n>>> 已保存：{out}")


if __name__ == "__main__":
    asyncio.run(main())
