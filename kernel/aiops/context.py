# -*- coding: utf-8 -*-
"""上下文策略：结构化草稿（Scratchpad）。

**这是内核里最值钱的一段。**

问题：工具会返回几千行日志。如果把原始输出直接塞进对话历史，上下文占用是
O(数据量)——几轮就爆，而且越到后面模型越抓不住重点。

做法：**原始数据落盘，上下文只放「结构化草稿」**——
    证据（evidence）/ 假设（hypotheses）/ 待验证项，每条附一个文件引用。
上下文占用因此从 O(数据量) 降为 O(结论数)，与日志有多长无关。

默认策略是「结构化草稿」。蓝图提到的另外三种（滑动窗口 / 递归摘要 / 检索式注入）
后续按需挂上——它们的插入点在 `Scratchpad.to_context()`。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path


# ---------------- 原始数据落盘 ----------------

class RawStore:
    """把工具原始输出落盘，返回可引用的相对路径。"""

    def __init__(self, base_dir: str | Path) -> None:
        self.base = Path(base_dir)
        self.base.mkdir(parents=True, exist_ok=True)

    def save(self, trace_id: str, step: int, tool: str, text: str) -> str:
        d = self.base / trace_id
        d.mkdir(parents=True, exist_ok=True)
        safe_tool = re.sub(r"[^\w.-]", "_", tool)
        p = d / f"step{step:02d}-{safe_tool}.txt"
        p.write_text(text, encoding="utf-8")
        return str(p.relative_to(self.base.parent)).replace("\\", "/")


# ---------------- 摘要 ----------------

def digest(text: str, limit: int = 400) -> str:
    """把工具输出压成进上下文的摘要。

    默认实现是「去掉噪声 + 截断」，刻意保持确定性，便于实验复现。
    升级点：换成 LLM 递归摘要（蓝图四策略之一），接口不变。
    """
    if not text:
        return "(空输出)"
    lines = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return "(空输出)"

    noise = ("connection accepted", "connection closed", "end connection")
    kept = [ln for ln in lines if not any(n in ln.lower() for n in noise)]
    kept = kept or lines

    head = "\n".join(kept[:6])
    if len(head) > limit:
        head = head[:limit] + "…"
    more = f"（共 {len(lines)} 行，此处摘录 {min(6, len(kept))} 行）" if len(lines) > 6 else ""
    return f"{head}{more}"


# ---------------- 草稿 ----------------

@dataclass
class Observation:
    step: int
    tool: str
    args: dict
    summary: str
    raw_ref: str
    ok: bool = True
    blocked: bool = False
    duration_ms: int = 0


@dataclass
class Evidence:
    """结构化证据。字段刻意对齐工单 trace schema，方便与评测 harness 对接。"""

    step: int
    by_tool: str
    source: str          # 实际执行的命令 / 查询
    summary: str
    raw_ref: str = ""


@dataclass
class Scratchpad:
    task: str
    observations: list[Observation] = field(default_factory=list)
    evidence: list[Evidence] = field(default_factory=list)
    hypotheses: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    # ---- 写入 ----
    def add_observation(self, obs: Observation) -> None:
        self.observations.append(obs)

    def add_evidence(self, ev: Evidence) -> None:
        self.evidence.append(ev)

    def add_note(self, text: str) -> None:
        if text:
            self.notes.append(text)

    def set_hypotheses(self, items: list[str]) -> None:
        if items:
            self.hypotheses = items

    # ---- 读取 ----
    def recent_calls(self, window: int) -> list[tuple[str, str]]:
        """最近 window 次调用，用于重复动作检测。"""
        return [
            (o.tool, _stable(o.args))
            for o in self.observations[-window:]
        ]

    def to_context(self, max_obs: int = 20, summary_chars: int = 400) -> str:
        """渲染成喂给模型的文本。**只含摘要与引用，不含原始数据。**"""
        parts: list[str] = [f"# 任务\n{self.task}"]

        if self.hypotheses:
            parts.append("# 当前假设\n" + "\n".join(f"- {h}" for h in self.hypotheses))

        if self.evidence:
            lines = [
                f"- [E{i}] {e.by_tool}：{e.summary}（来源：{e.source}；原始：{e.raw_ref or '—'}）"
                for i, e in enumerate(self.evidence, 1)
            ]
            parts.append("# 已收集证据\n" + "\n".join(lines))

        if self.observations:
            shown = self.observations[-max_obs:]
            skipped = len(self.observations) - len(shown)
            lines = []
            if skipped > 0:
                lines.append(f"（更早的 {skipped} 条观测已移出上下文，需要时可重新取证）")
            for o in shown:
                flag = "已拒绝" if o.blocked else ("失败" if not o.ok else "成功")
                lines.append(
                    f"- 第{o.step}步 {o.tool}({_brief(o.args)}) → {flag}："
                    f"{_clip(o.summary, summary_chars)}"
                )
            parts.append("# 观测记录\n" + "\n".join(lines))

        if self.notes:
            parts.append("# 备注\n" + "\n".join(f"- {n}" for n in self.notes))

        return "\n\n".join(parts)


def _stable(obj: dict) -> str:
    return repr(sorted(obj.items()))


def _brief(obj: dict) -> str:
    if not obj:
        return ""
    return ", ".join(f"{k}={v!r}" for k, v in list(obj.items())[:3])


def _clip(text: str, limit: int) -> str:
    text = text.replace("\n", " ⏎ ")
    return text if len(text) <= limit else text[:limit] + "…"
