#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务三 · 演示3：假恢复反例（命令成功但业务未恢复 → 不关单、不重试）。

真实诊断 + 真实执行 + 真实业务探针，不是 mock：
    注入 payment_timeout（ms-orders 内存态）→ 真实 OrderBusinessDown 告警与工单
    → Agent 定位 ms-orders，方案含 docker restart ms-orders
    → 额外停止 ms-redis（持久下游故障，重启 orders 修不好）
    → 审批 + 平台执行 docker restart ms-orders：命令成功（exit_code 0，账本 success）
    → 自动采证：业务探针仍连续失败（redis 未恢复）
    → 工单保持打开（auto_closed=False），不重复执行修复动作
    → 清理：启动 ms-redis，探针恢复

证明「命令返回成功 ≠ 业务恢复」。结果落盘 $DRILL_HOME/results/false-recovery-<时间>.json。
本脚本是受控反例，不计入主演示/盲测的目标选对率。

用法（在 Docker 主机、平台已开启业务探针与自动诊断）：
    python eval/drill/false_recovery.py --actor 值班长
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "eval" / "drill"))

import blind_ab as B  # noqa: E402  复用 api/docker/探针/告警/工单 驱动

OUT = B.OUT
SHOP = os.environ.get("AIOPS_SHOP_URL", "http://127.0.0.1:8084")


def shop(path: str) -> dict:
    with urllib.request.urlopen(SHOP + path, timeout=10) as r:
        return json.loads(r.read().decode() or "{}")


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def run(args: argparse.Namespace) -> dict:
    rec: dict = {"drill": "false_recovery", "started_at": now(), "steps": {}}
    host = args.docker_host

    if B.active_order_alerts():
        rec["result"] = "blocked"
        rec["error"] = "已有未消解的 OrderBusinessDown 告警，先处理再跑反例"
        return rec
    pre = B.wait_probe(passes=1, limit_s=30)
    rec["steps"]["precheck"] = pre
    if not pre["passed"]:
        rec["result"] = "blocked"
        rec["error"] = "注入前业务探针就不健康"
        return rec

    injected = False
    redis_stopped = False
    try:
        # 1) 真实故障：payment_timeout（容器全部在线）
        shop("/admin/shop-reset?confirm=1")
        shop("/admin/shop-fault?mode=payment_timeout&on=1")
        injected = True
        rec["steps"]["inject"] = {"at": now(), "fault": "payment_timeout"}

        # 2) 等真实告警与自动工单
        t0 = now()
        alert = B.wait_alert(t0, args.wait_alert)
        if not alert:
            rec["result"] = "no_alert"
            rec["error"] = f"{args.wait_alert}s 内未收到业务告警"
            return rec
        rec["alert_id"] = alert["id"]
        case_id = B.wait_case(alert["id"], args.wait_case)
        if not case_id:
            rec["result"] = "no_case"
            rec["error"] = "告警已产生但没有生成工单"
            return rec
        rec["case_id"] = case_id
        code, case = B.api("GET", f"/api/team/{case_id}")
        if code != 200:
            rec["result"] = "case_read_failed"
            return rec

        # 3) 方案必须含 docker restart ms-orders（不强行执行方案外动作）
        writes = B.write_commands(case)
        picked = next((w for w in writes
                       if w["verb"] == "restart" and w["container"] == "ms-orders"), None)
        rec["steps"]["diagnosis"] = {
            "root_cause": (case.get("diagnosis") or {}).get("root_cause"),
            "write_commands": [w["command"] for w in writes],
        }
        if not picked:
            rec["result"] = "no_orders_restart_step"
            rec["error"] = "本工单方案没有 docker restart ms-orders，无法构造该反例，请重跑"
            return rec

        # 4) 额外停止 ms-redis：持久下游故障，重启 orders 修不好
        stop = B.docker(["docker", "stop", "ms-redis"], host)
        redis_stopped = stop.get("exit_code") == 0
        rec["steps"]["stop_redis"] = stop
        if not redis_stopped:
            rec["result"] = "inject_failed"
            rec["error"] = "停止 ms-redis 失败"
            return rec

        # 5) 审批 + 平台执行 docker restart ms-orders（命令会成功）
        code, body = B.api("POST", f"/api/team/{case_id}/approval",
                           {"actor": args.actor, "note": "假恢复反例：批准"})
        rec["steps"]["approval"] = {"code": code, "status": (body or {}).get("status")}
        code, body = B.api("POST", f"/api/team/{case_id}/execution",
                           {"actor": args.actor, "action": "restart_container",
                            "params": {"container": "ms-orders"}, "note": "假恢复反例：平台执行"})
        exe = (body or {}).get("execution") or {}
        rec["steps"]["execution"] = {
            "code": code, "status": (body or {}).get("status"),
            "exit_code": exe.get("exit_code"), "ledger_result": exe.get("ledger_result"),
            "action_id": exe.get("action_id"), "approval_id": exe.get("approval_id"),
        }
        command_succeeded = exe.get("exit_code") == 0

        # 6) 自动采证：业务探针仍失败（redis 未恢复）→ 不许关单
        time.sleep(args.settle)
        code, body = B.api("POST", f"/api/team/{case_id}/verify-auto",
                           {"actor": args.actor, "note": "假恢复反例：自动采证"})
        rec["steps"]["verify"] = {
            "code": code, "auto_closed": (body or {}).get("auto_closed"),
            "status": (body or {}).get("status"),
            "verdict_passed": ((body or {}).get("evidence") or {}).get("verdict", {}).get("passed"),
        }
        code, after = B.api("GET", f"/api/team/{case_id}")
        final_status = (after or {}).get("status")
        rec["final_status"] = final_status

        not_closed = final_status != "closed" and not (body or {}).get("auto_closed")
        rec["command_succeeded"] = command_succeeded
        rec["business_recovered"] = not not_closed  # 业务未恢复
        rec["ticket_stayed_open"] = not_closed
        rec["result"] = "scored"
        rec["passed"] = bool(command_succeeded and not_closed)
        return rec
    finally:
        # 7) 清理：恢复 redis、清除故障、等探针恢复
        if redis_stopped:
            rec["steps"]["start_redis"] = B.docker(["docker", "start", "ms-redis"], host)
        if injected:
            try:
                shop("/admin/shop-fault?mode=&on=0")
            except Exception as exc:  # noqa: BLE001
                rec["steps"]["clear_fault_error"] = str(exc)
        rec["steps"]["recovery"] = B.wait_probe(passes=3, limit_s=args.wait_recover)
        rec["finished_at"] = now()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--actor", default="值班长")
    p.add_argument("--docker-host", default=os.environ.get("DRILL_DOCKER_HOST", ""))
    p.add_argument("--wait-alert", type=int, default=180)
    p.add_argument("--wait-case", type=int, default=600)
    p.add_argument("--wait-recover", type=int, default=180)
    p.add_argument("--settle", type=int, default=15)
    args = p.parse_args()

    rec = run(args)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"false-recovery-{datetime.now().strftime('%H%M%S')}.json"
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: rec.get(k) for k in
                      ("drill", "result", "case_id", "command_succeeded",
                       "ticket_stayed_open", "final_status", "passed", "error")},
                     ensure_ascii=False, indent=2))
    print(f"\n结果已写入 {path}")
    raise SystemExit(0 if rec.get("passed") else 1)


if __name__ == "__main__":
    main()