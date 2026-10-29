# -*- coding: utf-8 -*-
"""纯 Python 评测 harness。

输入：`evidence/cases.json`（case manifest）+ 每个 case 指向的 trace JSON。
输出：可 JSON 序列化的汇总与 Markdown 报告。

边界：
- 只统计 `excluded != true` 的 trace；
- 根因准确率只报 Avg@1（trace 只记录一个结论），不伪造 top-k；
- N 很小的时候在报告里明说，不能据此做显著性结论。
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

CLEAN_STOP = "finish"


@dataclass
class CaseResult:
    case_id: str
    trace_path: str
    excluded: bool = False
    exclude_reason: str = ""
    expected_root_cause: str | None = None
    trace_id: str = ""
    stop_reason: str = ""
    root_cause: str | None = None
    success: bool = False
    steps: int = 0
    elapsed_s: float = 0.0
    total_tokens: int = 0
    cost_yuan: float = 0.0
    tool_calls: int = 0
    tool_failures: int = 0
    guardrail_blocks: int = 0
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "case_id": self.case_id,
            "trace_path": self.trace_path,
            "excluded": self.excluded,
            "exclude_reason": self.exclude_reason,
            "expected_root_cause": self.expected_root_cause,
            "trace_id": self.trace_id,
            "stop_reason": self.stop_reason,
            "root_cause": self.root_cause,
            "success": self.success,
            "steps": self.steps,
            "elapsed_s": self.elapsed_s,
            "total_tokens": self.total_tokens,
            "cost_yuan": self.cost_yuan,
            "tool_calls": self.tool_calls,
            "tool_failures": self.tool_failures,
            "guardrail_blocks": self.guardrail_blocks,
            "error": self.error,
        }


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ValueError(f"JSON 解析失败：{path}（{e.msg}，第 {e.lineno} 行）") from e


def load_manifest(path: str | Path) -> dict:
    """读取并校验 case manifest；缺文件直接 FileNotFoundError。"""
    manifest_path = Path(path)
    data = _read_json(manifest_path)
    if not isinstance(data, dict) or not isinstance(data.get("cases"), list):
        raise ValueError(f"manifest 必须包含 cases 数组：{manifest_path}")
    seen = set()
    for index, case in enumerate(data["cases"]):
        if not isinstance(case, dict) or not case.get("id") or not case.get("trace"):
            raise ValueError(f"第 {index + 1} 个 case 缺少 id 或 trace")
        if case["id"] in seen:
            raise ValueError(f"case id 重复：{case['id']}")
        seen.add(case["id"])
    return data


def _trace_path(value: str, base_dir: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base_dir / path


def _display_path(path: Path, base_dir: Path) -> str:
    """报告里尽量用仓库相对路径，避免写死本机绝对路径。"""
    try:
        return path.resolve().relative_to(base_dir.resolve()).as_posix()
    except ValueError:
        return str(path)


def _evaluate_case(case: dict, base_dir: Path) -> CaseResult:
    trace_file = _trace_path(str(case["trace"]), base_dir)
    result = CaseResult(
        case_id=str(case["id"]),
        trace_path=_display_path(trace_file, base_dir),
        excluded=bool(case.get("excluded", False)),
        exclude_reason=str(case.get("exclude_reason", "")),
        expected_root_cause=case.get("expected_root_cause"),
    )
    if result.excluded:
        return result
    try:
        trace = _read_json(trace_file)
    except FileNotFoundError:
        result.error = "trace 文件不存在"
        return result
    except ValueError as e:
        result.error = str(e)
        return result
    if not isinstance(trace, dict):
        result.error = "trace 顶层不是对象"
        return result

    outcome = trace.get("outcome") or {}
    steps = trace.get("steps") or []
    result.trace_id = str(trace.get("trace_id", ""))
    result.stop_reason = str(outcome.get("stop_reason", ""))
    result.root_cause = outcome.get("root_cause")
    result.steps = int(outcome.get("steps") or len(steps))
    result.elapsed_s = float(outcome.get("elapsed_s") or 0.0)
    result.total_tokens = int(
        outcome.get("total_tokens")
        or (outcome.get("prompt_tokens") or 0) + (outcome.get("completion_tokens") or 0)
    )
    result.cost_yuan = float(outcome.get("cost_yuan") or 0.0)
    tool_steps = [step for step in steps if step.get("action") and step.get("action") != "finish"]
    result.tool_calls = len(tool_steps)
    result.tool_failures = sum(1 for step in tool_steps if not step.get("ok"))
    guardrails = trace.get("guardrails") or {}
    if guardrails:
        # guardrails 汇总已是权威计数；steps[].blocked 可能只是同一事件的明细，
        # 两者相加会重复计数，因此只在 guardrails 为空时回退统计 blocked。
        result.guardrail_blocks = sum(int(v) for v in guardrails.values() if isinstance(v, int))
    else:
        result.guardrail_blocks = sum(1 for step in steps if step.get("blocked"))

    expected = result.expected_root_cause
    root_ok = expected is None or result.root_cause == expected
    result.success = result.stop_reason == CLEAN_STOP and root_ok
    return result


def _avg(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 6) if values else None


def evaluate_manifest(manifest_path: str | Path) -> dict:
    """计算汇总指标。

    分母口径：
    - eligible = manifest 中 excluded != true 的全部案例；
    - 成功率与 Avg@1 的分母都是 eligible，加载失败按失败/判错计入；
    - 均值类指标只对成功加载的 trace 计算，并单独标注样本数。
    """
    manifest_path = Path(manifest_path)
    manifest = load_manifest(manifest_path)
    base_dir = manifest_path.resolve().parent.parent
    cases = [_evaluate_case(case, base_dir) for case in manifest["cases"]]

    eligible = [c for c in cases if not c.excluded]
    loaded = [c for c in eligible if not c.error]
    failed = [c for c in eligible if c.error]
    labeled = [c for c in eligible if c.expected_root_cause]
    correct = [
        c for c in labeled
        if not c.error and c.root_cause == c.expected_root_cause
    ]
    calls = sum(c.tool_calls for c in loaded)
    failures = sum(c.tool_failures for c in loaded)
    stop_reasons: dict[str, int] = {}
    for case in loaded:
        stop_reasons[case.stop_reason] = stop_reasons.get(case.stop_reason, 0) + 1

    return {
        "schema_version": "1.1",
        "generated_at": datetime.now().astimezone().isoformat(),
        "manifest": _display_path(manifest_path, base_dir),
        "eligible_runs": len(eligible),
        "valid_loaded_runs": len(loaded),
        "failed_loaded_runs": len(failed),
        "excluded_runs": [c.to_dict() for c in cases if c.excluded],
        "failed_runs": [c.to_dict() for c in failed],
        "success_rate": round(sum(1 for c in eligible if c.success) / len(eligible), 4)
        if eligible else None,
        "root_cause_accuracy_avg_at_1": (
            round(len(correct) / len(labeled), 4) if labeled else None
        ),
        "labeled_runs": len(labeled),
        "avg_steps": _avg([float(c.steps) for c in loaded]),
        "avg_elapsed_s": _avg([c.elapsed_s for c in loaded]),
        "avg_total_tokens": _avg([float(c.total_tokens) for c in loaded]),
        "avg_cost_yuan": _avg([c.cost_yuan for c in loaded]),
        "avg_sample_runs": len(loaded),
        "tool_calls": calls,
        "tool_failures": failures,
        "tool_failure_rate": round(failures / calls, 4) if calls else None,
        "guardrail_blocks": sum(c.guardrail_blocks for c in loaded),
        "stop_reasons": stop_reasons,
        "cases": [c.to_dict() for c in cases],
        "limits": [
            f"N(eligible)={len(eligible)}，样本量不足以支撑统计显著性。",
            "成功率与 Avg@1 的分母为 eligible（含加载失败）；均值仅基于成功加载的 "
            f"{len(loaded)} 条 trace。",
            "根因指标只报 Avg@1；trace 只记录单一结论，不伪造 top-k。",
            "legacy-pre-trace-fix 的 trace 已排除，不进入任何统计。",
        ],
    }


def _fmt(value: Any) -> str:
    return "—" if value is None else str(value)


def render_markdown(summary: dict) -> str:
    eligible = summary["eligible_runs"]
    lines = [
        "# 评测基线（本地 harness）",
        "",
        f"- 生成时间：{summary['generated_at']}",
        f"- 数据源：`{summary['manifest']}`",
        f"- 有效运行数：**N={eligible}**（eligible，含加载失败）",
        f"- 成功加载 / 加载失败：{summary['valid_loaded_runs']} / {summary['failed_loaded_runs']}",
        "",
        f"> **限制**：N={eligible}，不能支撑统计显著性。根因准确率只报 Avg@1，"
        "trace 只记录单一结论，不伪造 top-k。",
        "",
        "## 样本",
        "",
        "| case | trace | 状态 | 说明 |",
        "| --- | --- | --- | --- |",
    ]
    for case in summary["cases"]:
        if case["excluded"]:
            status, note = "已排除", case["exclude_reason"]
        elif case["error"]:
            status, note = "加载失败", case["error"]
        else:
            status = "有效"
            note = f"root_cause={case['root_cause']} · stop={case['stop_reason']}"
        lines.append(
            f"| `{case['case_id']}` | `{case['trace_path']}` | {status} | {note or '—'} |"
        )

    lines += [
        "",
        "## 指标",
        "",
        "| 指标 | 值 | 分母/样本 |",
        "| --- | --- | --- |",
        f"| 成功率 | {_fmt(summary['success_rate'])} | eligible N={eligible}，"
        "加载失败计失败 |",
        f"| 根因准确率 Avg@1 | {_fmt(summary['root_cause_accuracy_avg_at_1'])} | "
        f"有标准答案的 eligible 案例 {summary['labeled_runs']} 条，加载失败判错 |",
        f"| 平均步数 | {_fmt(summary['avg_steps'])} | 成功加载 {summary['avg_sample_runs']} 条 |",
        f"| 平均耗时（s） | {_fmt(summary['avg_elapsed_s'])} | 成功加载 {summary['avg_sample_runs']} 条 |",
        f"| 平均 tokens | {_fmt(summary['avg_total_tokens'])} | 成功加载 {summary['avg_sample_runs']} 条 |",
        f"| 平均费用（元） | {_fmt(summary['avg_cost_yuan'])} | 成功加载 {summary['avg_sample_runs']} 条 |",
        f"| 工具调用数 / 失败数 | {summary['tool_calls']} / {summary['tool_failures']} | "
        f"成功加载 {summary['avg_sample_runs']} 条 |",
        f"| 工具调用失败率 | {_fmt(summary['tool_failure_rate'])} | "
        f"成功加载 {summary['avg_sample_runs']} 条 |",
        f"| 护栏拦截次数 | {summary['guardrail_blocks']} | "
        "guardrails 非空时以汇总为准，否则回退 blocked steps，不双计 |",
        f"| stop_reason 分布 | {json.dumps(summary['stop_reasons'], ensure_ascii=False)} | "
        f"成功加载 {summary['avg_sample_runs']} 条 |",
        "",
        "## 排除与限制",
        "",
    ]
    for limit in summary["limits"]:
        lines.append(f"- {limit}")
    for case in summary["excluded_runs"]:
        lines.append(f"- 已排除 `{case['case_id']}`：{case['exclude_reason'] or '未说明原因'}")
    lines.append("")
    return "\n".join(lines)


def write_report(summary: dict, *, markdown_path: str | Path, json_path: str | Path) -> tuple[Path, Path]:
    md = Path(markdown_path)
    js = Path(json_path)
    md.parent.mkdir(parents=True, exist_ok=True)
    js.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(render_markdown(summary), encoding="utf-8")
    js.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return md, js
