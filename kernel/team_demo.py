# -*- coding: utf-8 -*-
"""离线三岗演示 CLI（P2）。

默认用本地 fixture 跑 调度→诊断→处置，停在 awaiting_approval 并写出工单；
加 ``--approve`` 模拟人工审批与验证，再执行 closure 写出 04/05 产物。
不连模型、不连服务器、不执行任何真实处置命令。

用法（任意 cwd 均可）::

    python kernel/team_demo.py
    python kernel/team_demo.py --approve
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime
from pathlib import Path

from aiops.fixture_runner import FixtureRoleRunner
from aiops.orchestrator import Orchestrator, TeamCase, TeamStatus
from aiops.ticket_store import DISCLAIMER, write_case

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_ROOT = PROJECT_ROOT / "kernel" / "fixtures"


def _new_case_id() -> str:
    return f"T{datetime.now():%Y%m%d-%H%M%S}"


def default_ticket_dir() -> Path:
    return PROJECT_ROOT / "ops" / "tickets" / f"local-demo-{datetime.now():%Y%m%d-%H%M%S}"


async def run_demo(
    fixture_name: str, *, approve: bool, ticket_dir: Path,
) -> tuple[TeamCase, Path]:
    runner = FixtureRoleRunner(FIXTURES_ROOT / fixture_name)
    org = Orchestrator(runner)
    case = await org.start(runner.alert_text, case_id=_new_case_id())

    if approve and case.status is TeamStatus.AWAITING_APPROVAL:
        now = datetime.now().astimezone().isoformat()
        verification = dict(runner.verification)
        verification.update({"verified_by": "离线人工演示（模拟）", "verified_at": now})
        case = await org.approve(
            case, approved_by="离线人工演示（模拟）", verification=verification,
            note="离线 fixture 演示中的模拟人工审批，不是真实操作。",
        )

    write_case(case, ticket_dir, fixture_name=fixture_name, alert_meta=runner.alert)
    return case, ticket_dir


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="离线三岗 fixture 演示")
    parser.add_argument("--fixture", default="carts-db-500", help="fixture 名称（默认 carts-db-500）")
    parser.add_argument("--approve", action="store_true", help="模拟人工审批与验证，随后执行 closure")
    parser.add_argument("--ticket-dir", default=None, help="工单输出目录（默认 ops/tickets/local-demo-<timestamp>）")
    args = parser.parse_args(argv)

    out = Path(args.ticket_dir).expanduser().resolve() if args.ticket_dir else default_ticket_dir()
    print(f"[{DISCLAIMER}]")

    try:
        case, out = asyncio.run(run_demo(args.fixture, approve=args.approve, ticket_dir=out))
    except FileNotFoundError as e:
        print(f"[错误] 未知 fixture：{args.fixture}\n        {e}")
        return 2
    except ValueError as e:
        print(f"[错误] fixture 内容非法：{e}")
        return 2

    print(f"工单：{case.case_id}")
    print(f"状态：{case.status.value}（stop_reason={case.stop_reason}）")
    print(f"优先级：{case.priority}  受影响服务：{'、'.join(case.affected_services)}")
    if case.diagnosis:
        print(f"根因：{case.diagnosis.get('root_cause')}（置信度 {case.diagnosis.get('confidence')}）")
    if case.remediation:
        print(f"处置：{case.remediation.get('summary')}")
    if case.approval:
        print(f"审批：{case.approval.get('approved_by')}")
    if case.closure:
        print(f"复盘：{case.closure.get('report')}")

    print(f"产物目录：{out}")
    for name in ("index.html", "ticket.json", "team_trace.json", "01-dispatch.md",
                 "02-diagnosis.md", "03-remediation.md",
                 "04-approval.md", "05-report.md"):
        if (out / name).is_file():
            print(f"  - {name}")

    if case.status is TeamStatus.ABORTED:
        print(f"[失败] 编排中止：{case.stop_reason}")
        return 1
    if case.status is TeamStatus.AWAITING_APPROVAL and not args.approve:
        print("下一步：加 --approve 模拟人工审批与验证，再执行 closure。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
