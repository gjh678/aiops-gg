"""工单落盘：一张工单一个目录，结束后能整包归档。

tickets/<case_id>/
    01-dispatch.md     调度岗：分级与派单
    02-diagnosis.md    诊断岗：根因与证据
    03-remediation.md  处置岗：分级方案（需人工审批）
    04-approval.md     人工审批记录（审批后才有）
    05-report.md       复盘报告（关单后才有）
    case.json          完整状态，可用 case_from_dict 还原

为什么必须落盘：答辩要能当场翻出"这一次诊断"的证据链和审批记录，
而不是给一张截图。文件是纯文本，可以直接进论文附录。
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .orchestrator import TeamCase, TeamStatus
from .roles import Handoff, Role, RolePhase, RoleResult

_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def case_from_dict(d: dict) -> TeamCase:
    """把 case.json 还原成 TeamCase（服务重启后仍能审批关单）。"""

    def _role_result(r: dict) -> RoleResult:
        return RoleResult(
            role=Role(r["role"]),
            run_id=r["run_id"],
            ok=bool(r.get("ok")),
            stop_reason=r.get("stop_reason", ""),
            summary=r.get("summary", ""),
            output_refs=list(r.get("output_refs") or []),
            payload=dict(r.get("payload") or {}),
            phase=RolePhase(r["phase"]) if r.get("phase") else None,
            trace_path=r.get("trace_path", ""),
            elapsed_ms=float(r.get("elapsed_ms") or 0.0),
            tokens=int(r.get("tokens") or 0),
            cost_usd=float(r.get("cost_usd") or 0.0),
            model=r.get("model", ""),
            input=dict(r.get("input") or {}),
            steps=list(r.get("steps") or []),
            notes=list(r.get("notes") or []),
            error=r.get("error", ""),
            error_info=dict(r.get("error_info") or {}),
        )

    if not d.get("created_at") or not d.get("updated_at"):
        # 旧工单没有时间字段，保留旧行为，页面显示“未知”而不是伪造时间
        d = dict(d)
        d["created_at"] = d.get("created_at", "")
        d["updated_at"] = d.get("updated_at", "")
    return TeamCase(
        case_id=d["case_id"],
        alert=d["alert"],
        status=TeamStatus(d["status"]),
        created_at=d.get("created_at", ""),
        updated_at=d.get("updated_at", ""),
        current_role=d.get("current_role", ""),
        alert_id=d.get("alert_id", ""),
        priority=d.get("priority", ""),
        affected_services=list(d.get("affected_services") or []),
        role_runs=[_role_result(r) for r in d.get("role_runs") or []],
        handoffs=[Handoff.from_dict(h) for h in d.get("handoffs") or []],
        diagnosis=dict(d.get("diagnosis") or {}),
        remediation=dict(d.get("remediation") or {}),
        closure=dict(d.get("closure") or {}),
        stop_reason=d.get("stop_reason", ""),
        approval=dict(d.get("approval") or {}),
        verification=dict(d.get("verification") or {}),
        transitions=[dict(t) for t in (d.get("transitions") or [])],
    )


class TicketStore:
    """工单目录的读写。root 默认 `tickets/`，测试里换成临时目录。"""

    def __init__(self, root: str | Path = "tickets") -> None:
        self.root = Path(root)

    # ---------------- 路径 ----------------

    def case_dir(self, case_id: str) -> Path:
        if not _SAFE_ID.match(case_id):
            raise ValueError(f"非法工单号：{case_id!r}")
        return self.root / case_id

    # ---------------- 写 ----------------

    def save(self, case: TeamCase) -> Path:
        directory = self.case_dir(case.case_id)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "case.json").write_text(_json(case.to_dict()), encoding="utf-8")

        by_key = {(r.role, r.phase): r for r in case.role_runs}
        self._put(directory, "01-dispatch.md",
                  self._stage_md("① 调度岗 · 分级与派单",
                                 by_key.get((Role.REVIEW_DISPATCH, RolePhase.INTAKE)), case))
        self._put(directory, "02-diagnosis.md",
                  self._stage_md("② 诊断岗 · 根因与证据",
                                 by_key.get((Role.DIAGNOSIS, None)), case))
        self._put(directory, "03-remediation.md",
                  self._stage_md("③ 处置岗 · 方案（待人工审批）",
                                 by_key.get((Role.REMEDIATION, None)), case))

        approval = directory / "04-approval.md"
        if case.approval:
            approval.write_text(
                "# ④ 人工审批\n\n```json\n" + _json(case.approval)
                + "\n```\n\n## 验证结果\n\n```json\n" + _json(case.verification) + "\n```\n",
                encoding="utf-8",
            )
        elif approval.exists():
            approval.unlink()

        report = directory / "05-report.md"
        if case.closure:
            report.write_text(
                "# ⑤ 复盘报告\n\n" + str(case.closure.get("report", ""))
                + "\n\n## 知识候选\n\n```json\n"
                + _json(case.closure.get("knowledge_candidate") or {}) + "\n```\n",
                encoding="utf-8",
            )
        elif report.exists():
            report.unlink()

        return directory

    # ---------------- 读 ----------------

    def load(self, case_id: str) -> TeamCase | None:
        path = self.case_dir(case_id) / "case.json"
        if not path.is_file():
            return None
        return case_from_dict(json.loads(path.read_text(encoding="utf-8")))

    def list_recent(self, limit: int = 20) -> list[dict]:
        if not self.root.is_dir():
            return []
        items: list[dict] = []
        for path in self.root.glob("*/case.json"):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            items.append({
                "case_id": data.get("case_id", path.parent.name),
                "alert": data.get("alert", ""),
                "status": data.get("status", ""),
                "stop_reason": data.get("stop_reason", ""),
                "created_at": data.get("created_at", ""),
                "updated_at": data.get("updated_at", ""),
                "current_role": data.get("current_role", ""),
                "alert_id": data.get("alert_id", ""),
                "mtime": path.stat().st_mtime,
            })
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return items[:limit]

    # ---------------- 渲染 ----------------

    @staticmethod
    def _put(directory: Path, name: str, text: str) -> None:
        (directory / name).write_text(text, encoding="utf-8")

    @staticmethod
    def _stage_md(title: str, result: RoleResult | None, case: TeamCase) -> str:
        if result is None:
            return f"# {title}\n\n本岗未执行（工单状态：{case.status.value}）。\n"
        head = (
            f"# {title}\n\n"
            f"- 工单：`{case.case_id}`\n"
            f"- 告警：{case.alert}\n"
            f"- 岗位运行：`{result.run_id}`\n"
            f"- 状态：{'成功' if result.ok else '失败'}（{result.stop_reason}）\n"
            f"- 模型：{result.model or '未记录'}\n"
            f"- 耗时：{result.elapsed_ms:.0f} ms / 令牌：{result.tokens} / 成本：${result.cost_usd:.4f}\n"
        )
        if result.input:
            head += f"\n## 岗位输入\n\n```json\n{_json(result.input)}\n```\n"
        body = f"\n## 结论摘要\n\n{result.summary or '（无）'}\n\n## 结构化产出\n\n```json\n{_json(result.payload)}\n```\n"
        if result.steps:
            body += f"\n## ReAct 过程\n\n```json\n{_json(result.steps)}\n```\n"
        if result.notes:
            body += "\n## 运行备注\n\n" + "\n".join(f"- {n}" for n in result.notes) + "\n"
        return head + body
