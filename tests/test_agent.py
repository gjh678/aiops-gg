"""ReAct 内核：四重终止条件、重复动作检测、结论解析容错。

全部用脚本化 FakeLLM，不花钱、可重复。
"""

from __future__ import annotations

import json

import pytest

from agent.core import ReactAgent, parse_diagnosis
from llm.base import Completion, LLMBudgetExceeded, LLMError, Usage
from tools.base import BaseTool, ToolResult
from tools.registry import ToolRegistry


# ---------------- 测试替身 ----------------


class ScriptedLLM:
    """按顺序吐预设响应；脚本用完后重复最后一条。"""

    def __init__(self, script: list) -> None:
        self.model = "fake-model"
        self.script = script
        self.calls = 0

    async def chat(self, messages, *, tools=None, **kwargs):
        item = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(item, BaseException):
            raise item
        return item


class FakeTool(BaseTool):
    name = "query_metrics"
    description = "假指标查询"
    parameters = {
        "type": "object",
        "properties": {"promql": {"type": "string"}},
        "required": ["promql"],
    }

    def __init__(self, data: dict | None = None, vary: bool = True) -> None:
        self.data = data or {"series": [{"metric": {"job": "node"}, "value": [0, "99.1"]}]}
        self.vary = vary
        self.calls = 0

    async def _run(self, **kwargs):
        self.calls += 1
        payload = dict(self.data)
        if self.vary:
            # 每次返回不同数据，避免误触发"无新增信息"终止条件
            payload["call_seq"] = self.calls
        return ToolResult(ok=True, data=payload)


def tool_call_completion(name: str, args: dict, text: str = "") -> Completion:
    return Completion(
        text=text,
        model="fake-model",
        usage=Usage(prompt_tokens=100, completion_tokens=20, total_tokens=120),
        tool_calls=[
            {
                "id": f"call_{name}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(args)},
            }
        ],
        cost_usd=0.00001,
    )


def answer_completion(payload: dict | str, text: str = "") -> Completion:
    body = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return Completion(
        text=body,
        model="fake-model",
        usage=Usage(prompt_tokens=200, completion_tokens=80, total_tokens=280),
        cost_usd=0.00002,
    )


def make_agent(script: list, *, vary: bool = True, **kwargs):
    registry = ToolRegistry().register(FakeTool(vary=vary))
    return ReactAgent(ScriptedLLM(script), registry, **kwargs)


# ---------------- 正常路径 ----------------


async def test_happy_path_tool_then_answer():
    agent = make_agent(
        [
            tool_call_completion("query_metrics", {"promql": "cpu"}),
            answer_completion(
                {
                    "root_cause": "node-exporter 所在主机 CPU 打满",
                    "confidence": 0.82,
                    "evidence": ["CPU 使用率 99.1%"],
                    "suggested_action": "定位高 CPU 进程",
                    "risk": "low",
                }
            ),
        ]
    )

    result = await agent.run("CPU 告警")

    assert result.status == "answered"
    assert result.diagnosis.root_cause == "node-exporter 所在主机 CPU 打满"
    assert result.diagnosis.confidence == pytest.approx(0.82)
    assert result.diagnosis.evidence == ["CPU 使用率 99.1%"]
    assert len(result.steps) == 1
    assert result.steps[0].action == "query_metrics"
    assert result.total_tokens == 400
    assert result.total_cost_usd == pytest.approx(0.00003)


async def test_steps_recorded_for_replay():
    agent = make_agent(
        [
            tool_call_completion("query_metrics", {"promql": "a"}),
            answer_completion({"root_cause": "x", "confidence": 0.5}),
        ]
    )
    result = await agent.run("q")
    step = result.steps[0]
    assert step.index == 1
    assert step.action_input == {"promql": "a"}
    assert step.observation_summary.startswith("{")
    assert step.prompt_tokens == 100


# ---------------- 终止条件 ----------------


async def test_max_steps_terminates():
    loop_step = tool_call_completion("query_metrics", {"promql": "a"})
    agent = make_agent([loop_step], max_steps=5, max_repeats=99)
    result = await agent.run("q")

    assert result.status == "max_steps"
    assert len(result.steps) == 5
    assert any("步数上限" in n for n in result.notes)


async def test_budget_reserve_allows_forced_conclusion():
    """工具循环耗到上限时，必须留出预算给无工具 JSON 收口。"""

    class BudgetedLedger:
        def __init__(self, budget: float) -> None:
            self.budget_per_run_usd = budget
            self.run_usd = 0.0

        def record(self, cost: float) -> None:
            self.run_usd += cost

        def reset_run(self) -> None:
            self.run_usd = 0.0

    class BudgetedLLM:
        model = "fake-model"

        def __init__(self) -> None:
            self.ledger = BudgetedLedger(0.20)
            self.step_cost = 0.02
            self.final_cost = 0.03
            self.final_calls = 0
            self.final_kwargs: dict = {}

        async def chat(self, messages, *, tools=None, **kwargs):
            cost = self.final_cost if tools is None else self.step_cost
            if self.ledger.run_usd + cost > self.ledger.budget_per_run_usd:
                raise LLMBudgetExceeded(
                    f"已用 ${self.ledger.run_usd:.4f} + 预估 ${cost:.4f} > 上限 "
                    f"${self.ledger.budget_per_run_usd:.4f}"
                )
            self.ledger.record(cost)
            if tools is None:
                self.final_calls += 1
                self.final_kwargs = dict(kwargs)
                completion = answer_completion(
                    {"root_cause": "预算预留后成功收口", "confidence": 0.7}
                )
            else:
                completion = tool_call_completion("query_metrics", {"promql": "a"})
            completion.cost_usd = cost
            return completion

    llm = BudgetedLLM()
    agent = ReactAgent(
        llm,
        ToolRegistry().register(FakeTool()),
        max_steps=20,
        max_repeats=999,
    )

    result = await agent.run("q")

    assert result.status == "answered"
    assert any("预留预算" in n for n in result.notes)
    assert not any("原地打转" in n for n in result.notes)
    assert llm.final_calls == 1
    assert llm.final_kwargs.get("max_tokens") == 4096
    assert result.diagnosis.root_cause == "预算预留后成功收口"
    assert result.total_cost_usd <= 0.20


async def test_repeated_action_triggers_no_progress():
    same = tool_call_completion("query_metrics", {"promql": "same"})
    agent = make_agent([same], max_steps=10, max_repeats=2)
    result = await agent.run("q")

    assert result.status == "no_progress"
    assert any("重复动作" in n for n in result.notes)


async def test_identical_observations_trigger_no_progress():
    """参数不同但返回数据完全相同，也算原地打转。"""
    step1 = tool_call_completion("query_metrics", {"promql": "a"})
    step2 = tool_call_completion("query_metrics", {"promql": "b"})
    step3 = tool_call_completion("query_metrics", {"promql": "c"})
    agent = make_agent([step1, step2, step3], vary=False, max_steps=10, max_repeats=99)
    result = await agent.run("q")

    assert result.status == "no_progress"


async def test_budget_exceeded_is_caught():
    agent = make_agent([LLMBudgetExceeded("超预算")])
    result = await agent.run("q")

    assert result.status == "budget"
    assert any("预算" in n for n in result.notes)


async def test_llm_error_is_caught():
    agent = make_agent([LLMError("boom")])
    result = await agent.run("q")

    assert result.status == "error"
    assert result.diagnosis.root_cause == ""


# ---------------- 解析容错 ----------------


def test_parse_plain_json():
    d = parse_diagnosis('{"root_cause":"a","confidence":0.9,"evidence":["e1"]}')
    assert d.root_cause == "a"
    assert d.confidence == pytest.approx(0.9)


def test_parse_markdown_wrapped_json():
    text = '```json\n{"root_cause":"b","confidence":"0.7","evidence":"e"}\n```'
    d = parse_diagnosis(text)
    assert d.root_cause == "b"
    assert d.confidence == pytest.approx(0.7)
    assert d.evidence == ["e"]


def test_parse_json_with_surrounding_text():
    text = '我查完了，结论是 {"root_cause":"c","confidence":1.5} 以上。'
    d = parse_diagnosis(text)
    assert d.root_cause == "c"
    assert d.confidence == 1.0  # 超界要被夹住


def test_parse_non_json_falls_back_to_text():
    d = parse_diagnosis("CPU 看起来有点高")
    assert d.root_cause.startswith("CPU")
    assert d.confidence == 0.0


def test_parse_empty():
    d = parse_diagnosis("")
    assert d.root_cause == "模型未给出结论"


async def test_reset_budget_is_safe_without_ledger():
    """ScriptedLLM 没有 ledger 属性，reset 不应抛异常。"""
    agent = make_agent([answer_completion({"root_cause": "x", "confidence": 0.5})])
    agent.reset_budget()
    result = await agent.run("q")
    assert result.status == "answered"


async def test_consecutive_runs_do_not_share_budget():
    """回归：CostLedger 是进程级单例，不 reset 会让第 N 次运行误判超预算。"""
    from llm.base import Completion, Usage
    from llm.cost import CostLedger

    class LedgerLLM(ScriptedLLM):
        def __init__(self, script, ledger):
            super().__init__(script)
            self.ledger = ledger

    ledger = CostLedger(budget_per_run_usd=0.001)
    script = [answer_completion({"root_cause": "ok", "confidence": 0.6})] * 5
    llm = LedgerLLM(script, ledger)
    agent = ReactAgent(llm, ToolRegistry().register(FakeTool()))

    for _ in range(5):
        # 每次手动累加一笔，模拟真实花费
        ledger.record("gpt-4o", Usage(prompt_tokens=5000, completion_tokens=500))
        result = await agent.run("q")
        assert result.status == "answered", f"第 {_ + 1} 次被误判为 {result.status}"
