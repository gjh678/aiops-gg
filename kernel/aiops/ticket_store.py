# -*- coding: utf-8 -*-
"""把 `TeamCase` 落成本地工单目录（P2 离线演示）。

产出与 `ops/tickets/_template/ticket.three-role.json` 尽量对齐的 ticket.json，
外加各阶段 Markdown 和一份 team_trace.json。只写文件，不做任何远端操作。
"""
from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

from .orchestrator import TeamCase, TeamStatus
from .roles import ROLE_LABELS, Role, RolePhase

DISCLAIMER = "离线 fixture 演示，不是真实线上诊断"

_STATUS_MAP = {
    TeamStatus.INTAKE: "dispatched",
    TeamStatus.DIAGNOSING: "diagnosing",
    TeamStatus.REMEDIATING: "diagnosing",
    TeamStatus.AWAITING_APPROVAL: "awaiting_approval",
    TeamStatus.CLOSING: "verifying",
    TeamStatus.CLOSED: "closed",
    TeamStatus.ABORTED: "aborted",
}

_STATUS_ENUM = [
    "dispatched", "diagnosing", "awaiting_approval",
    "executing", "verifying", "closed", "aborted",
]


def write_case(
    case: TeamCase, ticket_dir: str | Path, *,
    fixture_name: str = "", alert_meta: dict | None = None,
) -> dict[str, Path]:
    """写出工单目录，返回 {相对文件名: 绝对路径}。"""
    out = Path(ticket_dir)
    out.mkdir(parents=True, exist_ok=True)
    alert_meta = dict(alert_meta or {})
    written: dict[str, Path] = {}

    def put(name: str, text: str) -> None:
        path = out / name
        path.write_text(text, encoding="utf-8")
        written[name] = path

    put("01-dispatch.md", _dispatch_md(case))
    if case.diagnosis:
        put("02-diagnosis.md", _diagnosis_md(case))
    if case.remediation:
        put("03-remediation.md", _remediation_md(case))
    if case.approval:
        put("04-approval.md", _approval_md(case))
    if case.closure:
        put("05-report.md", _report_md(case))
    put("ticket.json", _json(_ticket(case, fixture_name, alert_meta)))
    put("team_trace.json", _json({
        "synthetic_fixture": True,
        "fixture": fixture_name,
        "disclaimer": DISCLAIMER,
        "case": case.to_dict(),
    }))

    artifacts = [
        n for n in ("ticket.json", "team_trace.json", "01-dispatch.md",
                    "02-diagnosis.md", "03-remediation.md", "04-approval.md", "05-report.md")
        if n in written
    ]
    put("index.html", _index_html(case, fixture_name, artifacts))
    return written


def _json(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def _intake_payload(case: TeamCase) -> dict:
    for run in case.role_runs:
        if run.role is Role.REVIEW_DISPATCH and run.phase is RolePhase.INTAKE:
            return dict(run.payload)
    return {}


def _ticket(case: TeamCase, fixture_name: str, alert_meta: dict) -> dict:
    diag = case.diagnosis
    plan = case.remediation
    intake = _intake_payload(case)
    now = datetime.now().astimezone().isoformat()
    return {
        "schema_version": "3.0",
        "ticket_id": case.case_id,
        "created_at": now,
        "alert": {
            "text": case.alert,
            "source": alert_meta.get("source", "fixture"),
            "received_at": alert_meta.get("received_at", now),
        },
        "status": _STATUS_MAP[case.status],
        "status_enum": list(_STATUS_ENUM),
        "priority": case.priority,
        "handoffs": [
            {
                "id": h.id,
                "from_role": ROLE_LABELS[h.from_role],
                "to_role": ROLE_LABELS[h.to_role],
                "at": h.at,
                "instruction": h.instruction,
                "artifact_ref": h.artifact_ref,
            }
            for h in case.handoffs
        ],
        "diagnosis": (
            {
                "by_role": "诊断岗",
                "findings": diag.get("findings", []),
                "conclusion": diag.get("summary", ""),
                "root_cause": diag.get("root_cause"),
                "confidence": diag.get("confidence"),
                "evidence_refs": [e.get("id") for e in diag.get("evidence", [])],
            }
            if diag else None
        ),
        "evidence": diag.get("evidence", []) if diag else [],
        "action_plan": {
            "by_role": "处置岗",
            "steps": plan.get("steps", []),
            "followups": plan.get("followups", []),
            "excluded_actions": plan.get("excluded_actions", []),
            "requires_approval": plan.get("requires_approval", True),
            "approval_items": plan.get("approval_items", []),
            "approval": {
                "approved": case.approval.get("approved"),
                "by": case.approval.get("approved_by"),
                "at": case.approval.get("at"),
                "approved_scope": case.approval.get("approved_scope", []),
                "excluded": case.approval.get("excluded", []),
                "note": case.approval.get("note"),
            },
            "execution": {
                "executed_by": None,
                "executed_at": None,
                "executed_at_source": None,
                "action": None,
                "verification": {
                    "checks": case.verification.get("checks", []),
                    "verified_by": case.verification.get("verified_by"),
                    "verified_at": case.verification.get("verified_at"),
                },
                "remaining_anomaly": None,
            },
            "notes": "离线 fixture 演示：仅生成审批方案，未执行任何命令。",
        },
        "model": {
            "name": "fixture", "version": fixture_name,
            "base_url": "none", "temperature": None,
        },
        "prompt": {"version": "fixture-v1", "sha256": None},
        "usage": {
            "prompt_tokens": 0, "completion_tokens": 0,
            "total_tokens": 0, "cost_yuan": 0.0,
        },
        "stop_reason": case.stop_reason,
        "metrics": {
            "started_at": None, "ended_at": None, "elapsed_s": None,
            "approval_wait_s": None, "elapsed_total_s": None,
            "elapsed_note": "离线 fixture 演示，不计真实耗时",
        },
        "report": "05-report.md" if case.closure else None,
        "synthetic_fixture": True,
        "fixture": fixture_name,
        "disclaimer": DISCLAIMER,
        "intake_summary": intake.get("summary", ""),
    }


# ---------------- 单文件 HTML ----------------

def _index_html(case: TeamCase, fixture_name: str, artifacts: list[str]) -> str:
    """生成单文件 index.html；所有动态文本都经过 html.escape。"""
    e = html.escape
    fixture = fixture_name or str(_intake_payload(case).get("fixture", ""))
    diag = case.diagnosis
    plan = case.remediation

    timeline = [
        f"<li><strong>{e(ROLE_LABELS[run.role])}"
        + (f" · {e(run.phase.value)}" if run.phase else "")
        + f"</strong> <code>{e(run.run_id)}</code> · {'成功' if run.ok else '失败'}"
        + (f" · {e(run.summary)}" if run.summary else "")
        + "</li>"
        for run in case.role_runs
    ] or ["<li>（暂无岗位运行）</li>"]
    handoffs = "".join(
        f"<li>{e(h.id)}：{e(ROLE_LABELS[h.from_role])} → {e(ROLE_LABELS[h.to_role])} · "
        f"{e(h.instruction)} · <code>{e(h.artifact_ref or '')}</code></li>"
        for h in case.handoffs
    ) or "<li>（暂无交接）</li>"
    findings = "".join(
        f"<li>{e(str(f.get('id')))}：{e(str(f.get('claim')))}（证据 "
        f"{e(', '.join(f.get('support_evidence_refs', [])))}，"
        f"置信度 {e(str(f.get('confidence')))}）</li>"
        for f in diag.get("findings", [])
    ) or "<li>（无）</li>"
    evidence_rows = "".join(
        f"<tr><td>{e(str(item.get('id')))}</td><td>{e(str(item.get('tool')))}</td>"
        f"<td>{e(str(item.get('summary')))}</td>"
        f"<td><code>{e(str(item.get('raw_ref')))}</code></td></tr>"
        for item in diag.get("evidence", [])
    ) or '<tr><td colspan="4">（无）</td></tr>'
    step_rows = "".join(
        f"<tr><td>{e(str(s.get('id')))}</td><td>{e(str(s.get('title')))}</td>"
        f"<td><code>{e(str(s.get('command')))}</code></td>"
        f"<td>{e(str(s.get('risk')))}</td></tr>"
        for s in plan.get("steps", [])
    ) or '<tr><td colspan="4">（无）</td></tr>'
    if case.approval:
        approval_html = (
            f'<p class="ok">审批：{e(str(case.approval.get("approved_by")))} · '
            f'{"同意" if case.approval.get("approved") else "未批准"} · '
            f'{e(str(case.approval.get("at") or "时间未记录"))}</p>'
        )
    else:
        approval_html = '<p class="warn">尚未审批：处置方案仅生成，未执行任何命令。</p>'
    checks = "".join(
        f"<tr><td>{e(str(c.get('id')))}</td><td>{e(str(c.get('what')))}</td>"
        f"<td>{e(str(c.get('expected')))}</td><td>{e(str(c.get('actual')))}</td>"
        f"<td>{'通过' if c.get('passed') else '未通过'}</td></tr>"
        for c in case.verification.get("checks", [])
    ) or '<tr><td colspan="5">（尚无验证结果）</td></tr>'
    links = "".join(f'<li><a href="{e(n)}">{e(n)}</a></li>' for n in artifacts) or "<li>（无）</li>"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>离线 fixture 演示 · {e(case.case_id)}</title>
<style>
body{{font-family:system-ui,"Microsoft YaHei",sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;line-height:1.6;color:#222}}
.banner{{background:#fff3cd;border:1px solid #e0b400;padding:.75rem 1rem;border-radius:6px;font-weight:600}}
.warn{{color:#8a4b00}} .ok{{color:#1a5e20}}
table{{border-collapse:collapse;width:100%;margin:.5rem 0}}
th,td{{border:1px solid #ccc;padding:.4rem .6rem;text-align:left;vertical-align:top}}
code{{background:#f2f2f2;padding:.1rem .25rem;border-radius:3px;word-break:break-all}}
</style>
</head>
<body>
<h1>离线 fixture 演示：{e(case.case_id)}</h1>
<p class="banner">{e(DISCLAIMER)}（fixture: {e(fixture)}，synthetic_fixture=true）</p>
<p><strong>告警：</strong>{e(case.alert)}<br>
<strong>状态：</strong>{e(case.status.value)} · <strong>优先级：</strong>{e(case.priority or "未定")} ·
<strong>受影响服务：</strong>{e("、".join(case.affected_services) or "无")}</p>

<h2>三岗时间线</h2>
<ol>{"".join(timeline)}</ol>
<h3>岗位交接</h3>
<ul>{handoffs}</ul>

<h2>根因</h2>
<p><strong>{e(str(diag.get("root_cause") or "未得出"))}</strong>
（置信度 {e(str(diag.get("confidence") or "—"))}）</p>
<p>{e(str(diag.get("summary") or ""))}</p>
<ul>{findings}</ul>

<h2>证据表</h2>
<table>
<thead><tr><th>编号</th><th>工具</th><th>摘要</th><th>原始引用</th></tr></thead>
<tbody>{evidence_rows}</tbody>
</table>

<h2>处置与审批</h2>
<p class="warn">处置方案只生成审批请求，未执行任何命令。</p>
<table>
<thead><tr><th>编号</th><th>步骤</th><th>拟执行命令</th><th>风险</th></tr></thead>
<tbody>{step_rows}</tbody>
</table>
{approval_html}

<h2>验证</h2>
<table>
<thead><tr><th>编号</th><th>验证项</th><th>期望</th><th>实际</th><th>结果</th></tr></thead>
<tbody>{checks}</tbody>
</table>

<h2>产物链接</h2>
<ul>{links}</ul>

<footer><p>{e(DISCLAIMER)}。本页由 ticket_store 本地生成，不依赖任何前端服务。</p></footer>
</body>
</html>
"""


# ---------------- Markdown ----------------

def _header(title: str) -> str:
    return f"# {title}\n\n> {DISCLAIMER}\n\n"


def _dispatch_md(case: TeamCase) -> str:
    intake = _intake_payload(case)
    services = "、".join(case.affected_services) or "（无）"
    return (
        _header("01 派单（复盘调度岗 intake）")
        + f"- 工单：{case.case_id}\n"
        + f"- 告警：{case.alert}\n"
        + f"- 优先级：{case.priority}\n"
        + f"- 受影响服务：{services}\n"
        + f"- 状态：{case.status.value}\n\n"
        + "## 调度摘要\n\n"
        + f"{intake.get('summary', '')}\n\n"
        + "## 交接\n\n"
        + ("\n".join(f"- {h.id}: {ROLE_LABELS[h.from_role]} → {ROLE_LABELS[h.to_role]}：{h.instruction}"
                     for h in case.handoffs[:1]) or "（尚未生成）")
        + "\n"
    )


def _diagnosis_md(case: TeamCase) -> str:
    diag = case.diagnosis
    findings = "\n".join(
        f"- {f.get('id')}：{f.get('claim')}（证据 {', '.join(f.get('support_evidence_refs', []))}，"
        f"置信度 {f.get('confidence')}）"
        for f in diag.get("findings", [])
    ) or "（无）"
    unverified = "\n".join(f"- {u}" for u in diag.get("unverified", [])) or "（无）"
    evidence = "\n".join(
        f"| {e.get('id')} | {e.get('tool')} | {e.get('summary')} | {e.get('raw_ref')} |"
        for e in diag.get("evidence", [])
    )
    return (
        _header("02 诊断（诊断岗）")
        + f"- 根因：{diag.get('root_cause')}\n"
        + f"- 置信度：{diag.get('confidence')}\n\n"
        + f"## 结论\n\n{diag.get('summary', '')}\n\n"
        + f"## 发现\n\n{findings}\n\n"
        + f"## 未证实项\n\n{unverified}\n\n"
        + "## 证据链\n\n| 编号 | 工具 | 摘要 | 原始引用 |\n| --- | --- | --- | --- |\n"
        + evidence + "\n"
    )


def _remediation_md(case: TeamCase) -> str:
    plan = case.remediation
    steps = "\n".join(
        f"### {s.get('id')} {s.get('title')}\n\n"
        f"- 动作：{s.get('action')}\n- 命令：`{s.get('command')}`\n"
        f"- 原因：{s.get('why')}\n- 预期：{s.get('expected')}\n"
        f"- 回滚：{s.get('rollback')}\n- 风险：{s.get('risk')}\n"
        for s in plan.get("steps", [])
    )
    approvals = "\n".join(
        f"- {a.get('id')}（对应 {a.get('step_ref')}）：`{a.get('command')}`，"
        f"影响 {a.get('impact')}，残余风险 {a.get('residual_risk')}"
        for a in plan.get("approval_items", [])
    ) or "（无）"
    return (
        _header("03 处置方案（处置岗）")
        + "本岗位只生成方案，**未执行任何命令**，需人工审批。\n\n"
        + f"## 风险等级\n\n{plan.get('risk')}\n\n"
        + f"## 步骤\n\n{steps}\n"
        + f"## 审批项\n\n{approvals}\n"
    )


def _approval_md(case: TeamCase) -> str:
    checks = "\n".join(
        f"- {c.get('id')}：{c.get('what')}，期望 {c.get('expected')}，"
        f"实际 {c.get('actual')}，通过={c.get('passed')}"
        for c in case.verification.get("checks", [])
    ) or "（无）"
    return (
        _header("04 人工审批与验证")
        + f"- 审批人：{case.approval.get('approved_by')}\n"
        + f"- 审批结论：{'同意' if case.approval.get('approved') else '未批准'}\n"
        + f"- 备注：{case.approval.get('note') or '（无）'}\n\n"
        + f"## 验证项\n\n{checks}\n"
    )


def _report_md(case: TeamCase) -> str:
    closure = case.closure
    candidate = closure.get("knowledge_candidate", {})
    return (
        _header("05 复盘报告（复盘调度岗 closure）")
        + f"- 工单：{case.case_id}\n"
        + f"- 最终状态：{case.status.value}\n"
        + f"- 根因：{case.diagnosis.get('root_cause')}\n\n"
        + f"## 复盘\n\n{closure.get('report', '')}\n\n"
        + "## 知识候选\n\n"
        + f"- 标题：{candidate.get('title', '')}\n"
        + f"- 根因：{candidate.get('root_cause', '')}\n"
        + f"- 证据引用：{', '.join(candidate.get('evidence_refs', []))}\n"
    )
