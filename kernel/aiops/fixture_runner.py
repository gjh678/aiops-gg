# -*- coding: utf-8 -*-
"""离线 fixture 岗位执行器（P2）。

三岗都读本地 fixture，返回结构化 `RoleResult`：不联网、不调用工具、
不执行任何处置命令。处置岗只产出审批方案；证据链全部指向 fixture 文件。
"""
from __future__ import annotations

import json
from pathlib import Path

from .orchestrator import RoleRequest
from .roles import Role, RolePhase, RoleResult

FIXTURE_MARK = "synthetic_fixture"


class FixtureRoleRunner:
    """按 fixture 内容模拟三岗。只做演示，不代表真实线上诊断。"""

    def __init__(self, fixture_dir: str | Path) -> None:
        self.fixture_dir = Path(fixture_dir)
        self._alert = self._load("alert.json")
        self._telemetry = self._load("telemetry.json")
        self._expected = self._load("expected.json")
        for name, data in (
            ("alert", self._alert), ("telemetry", self._telemetry),
            ("expected", self._expected),
        ):
            if data.get(FIXTURE_MARK) is not True:
                raise ValueError(f"{self.fixture_dir.name}/{name}.json 缺少 {FIXTURE_MARK}=true")
        self.fixture_name = self.fixture_dir.name
        self.alert = self._alert
        self.alert_text = self._alert["text"]
        self.verification = self._expected["verification"]

    def _load(self, name: str) -> dict:
        path = self.fixture_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"未知或缺失的 fixture 文件：{path}")
        return json.loads(path.read_text(encoding="utf-8"))

    async def run(self, request: RoleRequest) -> RoleResult:
        builders = {
            (Role.REVIEW_DISPATCH, RolePhase.INTAKE): self._intake,
            (Role.DIAGNOSIS, None): self._diagnosis,
            (Role.REMEDIATION, None): self._remediation,
            (Role.REVIEW_DISPATCH, RolePhase.CLOSURE): self._closure,
        }
        build = builders.get((request.role, request.phase))
        if build is None:
            return RoleResult(
                role=request.role, run_id=request.run_id, phase=request.phase,
                ok=False, stop_reason=f"unsupported_role:{request.role.value}",
            )
        payload, summary, output_ref = build()
        return RoleResult(
            role=request.role, run_id=request.run_id, phase=request.phase,
            ok=True, stop_reason="fixture", summary=summary,
            output_refs=[output_ref], payload=payload,
        )

    # ------------------------------------------------------------------
    def _intake(self) -> tuple[dict, str, str]:
        payload = {
            FIXTURE_MARK: True,
            "fixture": self.fixture_name,
            "priority": self._alert["priority"],
            "affected_services": list(self._alert["affected_services"]),
            "summary": self._telemetry["log_summary"],
            "evidence_refs": ["fixture://telemetry.json"],
        }
        return payload, self._alert["text"], "01-dispatch.md"

    def _evidence(self) -> list[dict]:
        at = self._alert["received_at"]
        items: list[dict] = []

        def add(tool: str, summary: str, ref: str) -> None:
            items.append({
                "id": f"E{len(items) + 1}", "by_role": "诊断岗", "at": at,
                "source": "tool", "tool": tool, "command": None,
                "summary": summary, "raw_ref": ref, "sha256": None,
            })

        for c in self._telemetry["container_status"]:
            add("fixture:container_status",
                f"{c['name']} 状态={c['state']}（退出码 {c.get('exit_code', '-')}）",
                "fixture://telemetry.json#container_status")
        for m in self._telemetry["metrics"]:
            add("fixture:metrics", f"{m['name']} {m['labels']} = {m['value']}",
                "fixture://telemetry.json#metrics")
        for line in self._telemetry["logs"].get("carts", [])[:1]:
            add("fixture:logs", f"carts 日志：{line}", "fixture://telemetry.json#logs.carts")
        for line in self._telemetry["logs"].get("carts-db", [])[:1]:
            add("fixture:logs", f"carts-db 日志：{line}",
                "fixture://telemetry.json#logs.carts-db")
        return items

    def _diagnosis(self) -> tuple[dict, str, str]:
        payload = {
            FIXTURE_MARK: True,
            "root_cause": self._expected["root_cause"],
            "confidence": self._expected["confidence"],
            "summary": self._expected["diagnosis_summary"],
            "findings": [dict(f) for f in self._expected["findings"]],
            "unverified": list(self._expected["unverified"]),
            "evidence": self._evidence(),
        }
        return payload, self._expected["diagnosis_summary"], "02-diagnosis.md"

    def _remediation(self) -> tuple[dict, str, str]:
        plan = self._expected["remediation"]
        payload = {
            FIXTURE_MARK: True,
            "requires_approval": plan["requires_approval"],
            "risk": plan["risk"],
            "steps": [dict(s) for s in plan["steps"]],
            "approval_items": [dict(a) for a in plan["approval_items"]],
            "followups": [dict(f) for f in plan["followups"]],
            "excluded_actions": [dict(x) for x in plan["excluded_actions"]],
            "executed": False,
            "summary": "处置方案已生成，等待人工审批；未执行任何命令",
        }
        return payload, payload["summary"], "03-remediation.md"

    def _closure(self) -> tuple[dict, str, str]:
        report = f"{self._expected['diagnosis_summary']}；处置经人工审批并在 fixture 中验证通过。"
        payload = {
            FIXTURE_MARK: True,
            "report": report,
            "knowledge_candidate": {
                "title": "carts-db 磁盘写满导致 /cart 500",
                "root_cause": self._expected["root_cause"],
                "evidence_refs": ["fixture://telemetry.json"],
            },
        }
        return payload, report, "05-report.md"
