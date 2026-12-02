#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务一/三 · 演示4：中断对账（可复跑、隔离、确定性）。

复现「动作已发出、平台尚未保存回执时中断」：
    prepared 事件落盘 → 进程中断（没有 completed）
    → 重启对账 reconcile_on_startup()（与 app/main.py lifespan 同一函数）
    → 该动作标记 unknown，工单 executing → failed
    → 即使业务随后恢复，也分别显示「业务已恢复」与「本次动作归因待确认」
    → has_unknown 命中，禁止自动重试

不碰生产 ops/audit、不打真实 SSH、不停容器：账本与工单都写在 DRILL_HOME 下的
隔离目录，可反复跑。结果落盘 $DRILL_HOME/results/interrupt-<时间>.json。

用法（在平台 release 目录或仓库根目录）：
    python eval/drill/interrupt_reconcile.py
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

DRILL_HOME = Path(os.environ.get("DRILL_HOME", "/root/drill"))
OUT = DRILL_HOME / "results"
LEDGER = DRILL_HOME / "interrupt-ledger.jsonl"
TICKETS = DRILL_HOME / "interrupt-tickets"

# 隔离环境：test 档不需要 ACCESS_TOKEN；账本/工单都指向 DRILL_HOME，不污染生产
os.environ["ENV"] = "test"
os.environ["ACTION_LEDGER_PATH"] = str(LEDGER)

from app import action_ledger, workflow  # noqa: E402
from app.config import get_settings  # noqa: E402
from team.orchestrator import TeamCase, TeamStatus  # noqa: E402
from team.store import TicketStore  # noqa: E402

CASE_ID = "C-INTERRUPT-DEMO"
COMMAND = "docker restart ms-orders"


def main() -> int:
    get_settings.cache_clear()
    LEDGER.parent.mkdir(parents=True, exist_ok=True)
    if LEDGER.exists():
        LEDGER.unlink()  # 每次从空账本开始，保证可复跑
    store = TicketStore(TICKETS)

    # 1) 一张正在执行的工单，带完整审批绑定
    case = TeamCase(case_id=CASE_ID, alert="【告警】OrderBusinessDown（critical）下单业务探测连续失败")
    case.status = TeamStatus.EXECUTING
    case.alert_id = "interrupt-demo"
    case.diagnosis = {"root_cause": "ms-orders", "confidence": 0.6}
    case.remediation = {"steps": [{"id": "S1", "command": COMMAND}]}
    case.approval = action_ledger.new_approval("值班长", "中断对账演示")
    store.save(case)

    # 2) 执行前持久化 prepared；随后「进程中断」——故意不调用 complete
    prepared = action_ledger.prepare(
        case_id=CASE_ID, asset_id="host-cloud-01", environment="prod",
        target_id="ms-orders", action="restart_container", command=COMMAND,
        approval=case.approval,
    )
    action_id = prepared["action_id"]
    assert action_ledger.latest(action_id)["result"] == "pending"

    # 3) 重启对账：与 app/main.py lifespan 调用的是同一个函数
    unknown = action_ledger.reconcile_on_startup()
    reconciled = [u["action_id"] for u in unknown]
    state = action_ledger.latest(action_id)

    # 4) 把对账结果落到工单（main.py 的同款处理）
    workflow.record(case, TeamStatus.FAILED, actor="系统", action="reconcile",
                    detail="动作结果未知：中断前未保存回执，待人工对账")
    case.verification = {
        **(case.verification or {}),
        "action_attribution": "unknown",
        "unknown_action_id": action_id,
    }

    # 5) 业务随后自行恢复：业务恢复 ≠ 本次动作归因成立，两者分开
    case.verification["evidence"] = {
        "passed": True, "conclusive": True, "mode": "business_probe",
        "reasons": ["业务探针连续 3 次通过（演示：业务已恢复）"],
    }
    store.save(case)

    retry_blocked = action_ledger.has_unknown(CASE_ID)
    ok = (
        action_id in reconciled
        and state["result"] == "unknown"
        and state["unknown_reason"] == "interrupted_before_receipt"
        and case.status is TeamStatus.FAILED
        and case.verification["action_attribution"] == "unknown"
        and case.verification["evidence"]["passed"] is True
        and retry_blocked
    )

    rec = {
        "drill": "interrupt_reconcile",
        "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "case_id": CASE_ID,
        "action_id": action_id,
        "approval_id": case.approval.get("approval_id"),
        "command": COMMAND,
        "command_hash": state.get("command_hash"),
        "reconciled_action_ids": reconciled,
        "ledger_result": state["result"],
        "unknown_reason": state["unknown_reason"],
        "case_status": case.status.value,
        "business_recovered": case.verification["evidence"]["passed"],
        "action_attribution": case.verification["action_attribution"],
        "retry_blocked": retry_blocked,
        "passed": ok,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"interrupt-{datetime.now().strftime('%H%M%S')}.json"
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(rec, ensure_ascii=False, indent=2))
    print(f"\n结果已写入 {path}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())