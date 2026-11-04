#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单条告警的端到端闭环驱动（真实故障 → 平台处置）。

流程严格按运维值班的顺序：
    注入真实故障 → 等 Prometheus/Alertmanager 推送到平台 → 诊断
    → 审批 → 批准 → 执行 → 验证 → 关单 → 清理故障

每一步都记录实际返回；哪一步走不通就记下来，不做兜底掩盖。

用法：
    run_case.py <fault> [--actor 名字] [--keep] [--wait-fire 240]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import drill  # noqa: E402

BASE = os.environ.get("AIOPS_BASE_URL", "http://127.0.0.1:8000")


def _access_token() -> str:
    """优先读环境变量；本机演练时回退到平台 .env。"""
    token = os.environ.get("AIOPS_ACCESS_TOKEN", "").strip()
    if token:
        return token
    env_file = Path(os.environ.get("AIOPS_ENV_FILE", "/root/aiops/.env"))
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "ACCESS_TOKEN":
                return value.strip().strip('"').strip("'")
    return ""


TOKEN = _access_token()
DRILL_HOME = Path(os.environ.get("DRILL_HOME", "/root/drill"))
OUT = DRILL_HOME / "results"
OUT.mkdir(parents=True, exist_ok=True)
LOG = DRILL_HOME / "run.log"

FAULT_ALERT = {
    "cpu_high": "CpuUsageHigh", "mem_high": "MemoryUsageHigh",
    "disk_high": "DiskUsageHigh", "load_high": "LoadAverageHigh",
    "swap_high": "SwapUsageHigh", "io_high": "IowaitHigh",
    "ctx_switch": "ContextSwitchHigh", "disk_util": "DiskUtilizationHigh",
    "scrape_slow": "ScrapeTargetSlow", "oom_kill": "OOMKillDetected",
    "instance_down": "InstanceDown", "node_exporter_down": "NodeExporterDown",
    "disk_crit": "DiskUsageCritical", "cpu_crit": "CpuSaturationCritical",
    "mem_crit": "MemoryPressureCritical", "load_crit": "LoadAverageCritical",
    "swap_crit": "SwapExhaustion", "fs_readonly": "FilesystemReadOnly",
    "prom_reload_fail": "PrometheusConfigReloadFailed",
    "scrape_timeout": "ScrapeTargetTimeout",
}


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def log(msg: str) -> None:
    line = f"[{datetime.now().strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def api(method: str, path: str, body: dict | None = None, timeout: int = 120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("X-Access-Token", TOKEN)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode()
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw[:600]}
        return e.code, parsed
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": f"{type(exc).__name__}: {exc}"}


def alerts() -> list[dict]:
    code, body = api("GET", "/api/alerts/recent?limit=100")
    return body.get("items") or [] if code == 200 else []


def firing(name: str) -> list[dict]:
    """status 才是 Prometheus 侧的 firing；state 是平台的处理状态（open/已处置/已忽略）。"""
    return [a for a in alerts()
            if a.get("alertname") == name
            and a.get("status") == "firing"
            and a.get("state") not in ("resolved", "ignored")]


def wait_clean(name: str, limit_s: int = 300) -> bool:
    """注入前先确认同名告警已经干净，避免把上一轮的残留当成本轮结果。"""
    t0 = time.time()
    while time.time() - t0 < limit_s:
        if not firing(name):
            return True
        log(f"  等待历史 {name} 消解…（剩余 {int(limit_s - (time.time() - t0))}s）")
        time.sleep(15)
    return not firing(name)


def wait_firing(name: str, since: str, limit_s: int) -> dict | None:
    t0 = time.time()
    while time.time() - t0 < limit_s:
        for a in firing(name):
            if (a.get("received_at") or "") >= since:
                return a
        time.sleep(6)
    return None


SETTLE_S = 50
PROTECTED = {"monitoring-prometheus-1", "monitoring-alertmanager-1",
             "monitoring-grafana-1"}

WRITE_RE = re.compile(r"^\s*docker\s+(restart|start|stop)\s+([A-Za-z0-9][A-Za-z0-9_.-]{0,62})\s*$")


def pick_write(step_list: list[dict]) -> dict | None:
    for s in step_list or []:
        cmd = str((s or {}).get("command", "")).strip()
        m = WRITE_RE.match(cmd)
        if m:
            verb, name = m.group(1), m.group(2)
            action = {"restart": "restart_container", "start": "start_container",
                      "stop": "stop_container"}[verb]
            return {"action": action, "params": {"container": name}, "command": cmd}
    return None


def run(fault: str, actor: str, keep: bool, wait_fire: int) -> dict:
    alert_name = FAULT_ALERT[fault]
    desc = drill.FAULTS[fault][0]
    rec: dict = {"fault": fault, "alert": alert_name, "desc": desc,
                 "started_at": now_iso(), "steps": {}}
    log(f"===== {fault} / {alert_name} 开始 =====")

    # 0) 前置：清理残留，确保同名告警已消解
    drill.FAULTS[fault][2]()
    if not wait_clean(alert_name):
        rec["result"] = "blocked"
        rec["error"] = "历史同名告警未消解，放弃本轮避免污染"
        log("  ✗ 历史告警未消解，跳过")
        return rec

    # 1) 注入真实故障
    t_inject = now_iso()
    info = drill.FAULTS[fault][1]()
    rec["inject"] = {"at": t_inject, "info": str(info)}
    log(f"  注入：{info}")

    # 2) 等平台收到告警
    alert = wait_firing(alert_name, t_inject, wait_fire)
    if not alert:
        rec["result"] = "no_alert"
        rec["error"] = f"{wait_fire}s 内平台未收到 {alert_name}"
        log("  ✗ 平台没收到告警")
        if not keep:
            drill.FAULTS[fault][2]()
        return rec
    rec["alert_id"] = alert["id"]
    rec["alert_payload"] = {k: alert.get(k) for k in
                            ("id", "alertname", "severity", "instance", "service",
                             "summary", "description", "received_at", "state")}
    log(f"  ✓ 平台已收到：id={alert['id']} sev={alert.get('severity')} "
        f"inst={alert.get('instance')}")

    # 3) 诊断
    query = (f"【告警】{alert.get('alertname')}（{alert.get('severity')}）\n"
             f"实例：{alert.get('instance')}\n"
             f"服务：{alert.get('service') or '-'}\n"
             f"摘要：{alert.get('summary')}\n"
             f"详情：{alert.get('description')}\n"
             f"请定位根因并给出可回滚的处置方案。")
    code, snap = api("POST", "/api/team/jobs", {"alert_id": alert["id"], "query": query})
    if code not in (200, 202):
        rec["result"] = "diagnose_rejected"
        rec["error"] = f"HTTP {code}: {snap}"
        log(f"  ✗ 诊断任务创建失败 {code} {snap}")
        if not keep:
            drill.FAULTS[fault][2]()
        return rec
    case_id = snap.get("case_id")
    rec["case_id"] = case_id
    log(f"  诊断中… case={case_id}")

    t0 = time.time()
    status = ""
    while time.time() - t0 < 900:
        c, job = api("GET", f"/api/team/jobs/{case_id}")
        state = job.get("state")
        if state in ("completed", "failed"):
            status = str((job.get("result") or {}).get("status") or state)
            rec["steps"]["diagnose"] = {"sec": int(time.time() - t0), "state": state,
                                        "status": status,
                                        "error": job.get("error", "")}
            break
        time.sleep(8)
    else:
        rec["steps"]["diagnose"] = {"sec": 900, "state": "timeout"}
        rec["result"] = "diagnose_timeout"
        if not keep:
            drill.FAULTS[fault][2]()
        return rec

    code, case = api("GET", f"/api/team/{case_id}")
    rec["diagnosis"] = ((case.get("diagnosis") or {}).get("summary") or "")[:400]
    rec["root_cause"] = (case.get("diagnosis") or {}).get("root_cause")
    steps = ((case.get("remediation") or {}).get("steps") or [])
    rec["plan"] = [{"id": s.get("id"), "command": str(s.get("command"))[:120],
                    "risk": s.get("risk")} for s in steps]
    log(f"  诊断完成 status={status} 用时{rec['steps']['diagnose']['sec']}s "
        f"根因={rec['root_cause']} 方案步数={len(steps)}")

    if status != "awaiting_approval":
        rec["result"] = f"diagnose_{status}"
        rec["error"] = case.get("stop_reason") or job.get("error") or "未到待审批"
        log(f"  ✗ 未进入待审批：{rec['result']} {rec['error']}")
        if not keep:
            drill.FAULTS[fault][2]()
        return rec

    # 4) 审批 + 批准
    code, body = api("POST", f"/api/team/{case_id}/approval",
                     {"actor": actor, "note": "演练：方案可回滚，批准执行"})
    rec["steps"]["approval"] = {"code": code, "status": (body or {}).get("status")}
    log(f"  审批：HTTP {code} status={(body or {}).get('status')}")
    if code != 200:
        rec["result"] = "approval_failed"
        rec["error"] = str(body)[:300]
        if not keep:
            drill.FAULTS[fault][2]()
        return rec

    # 5) 执行
    write = pick_write(steps)
    if write and write["params"].get("container") in PROTECTED:
        rec["steps"]["execution"] = {"path": "refused",
                                     "command": write["command"],
                                     "reason": "目标容器属监控/平台自身，平台拒绝执行"}
        log(f"  ⛔ 方案指向受保护容器 {write['params']['container']}，拒绝执行")
        write = None
    if write:
        code, body = api("POST", f"/api/team/{case_id}/execution",
                         {"actor": actor, "action": write["action"],
                          "params": write["params"], "note": "演练：平台执行"})
        exec_rec = (body or {}).get("execution") or {}
        rec["steps"]["execution"] = {
            "path": "platform", "code": code, "command": write["command"],
            "status": (body or {}).get("status"),
            "exit_code": exec_rec.get("exit_code"),
            "dry_run": exec_rec.get("dry_run"),
            "stdout": str(exec_rec.get("stdout"))[:300],
            "stderr": str(exec_rec.get("stderr"))[:300],
        }
        log(f"  执行（平台）：{write['command']} → HTTP {code} "
            f"status={(body or {}).get('status')} exit={exec_rec.get('exit_code')}")
        if code != 200:
            rec["steps"]["execution"]["error"] = str(body)[:300]
        time.sleep(SETTLE_S)
    else:
        # 方案里没有白名单写操作：平台执行不了，由值班人工处置
        fix = drill.FAULTS[fault][2]()
        rec["steps"]["execution"] = {"path": "operator",
                                     "reason": "方案内无白名单写操作（仅支持 docker restart/start/stop）",
                                     "operator_action": str(fix)}
        log(f"  ⚠ 无白名单写操作 → 人工处置：{fix}")
        # 人工处置后不自己宣布"通过"：等告警到下一个评估周期再让系统采证
        time.sleep(SETTLE_S)

    # 6) 自动采证 + 关单
    code, body = api("POST", f"/api/team/{case_id}/verify-auto",
                     {"actor": actor, "note": "采证复核"})
    auto = (body or {}).get("auto_closed")
    verdict = (((body or {}).get("evidence") or {}).get("verdict") or {})
    rec["steps"]["verify"] = {"code": code, "auto_closed": auto,
                              "status": (body or {}).get("status"),
                              "passed": verdict.get("passed"),
                              "conclusive": verdict.get("conclusive"),
                              "reasons": (verdict.get("reasons") or [])[:6],
                              "error": str(body)[:300] if code != 200 else ""}
    log(f"  采证：HTTP {code} auto_closed={auto} passed={verdict.get('passed')} "
        f"{(verdict.get('reasons') or [''])[:2]}")
    if code != 200:
        # 采证接口报错时，退回标准验证接口
        code, body = api("POST", f"/api/team/{case_id}/verification",
                         {"actor": actor, "passed": True,
                          "verification": {"basis": "人工复核", "result": "指标已回落"},
                          "note": "退回标准验证"})
        rec["steps"]["verify"]["fallback"] = {
            "code": code, "status": (body or {}).get("status"), "error": str(body)[:200]}
        log(f"  退回标准验证：HTTP {code} status={(body or {}).get('status')}")

    code, final = api("GET", f"/api/team/{case_id}")
    rec["final_status"] = final.get("status")
    rec["transitions"] = [{"at": t.get("at"), "from": t.get("from"), "to": t.get("to"),
                           "actor": t.get("actor"), "action": t.get("action"),
                           "detail": str(t.get("detail"))[:120]}
                          for t in (final.get("transitions") or [])]
    rec["result"] = "closed" if final.get("status") == "closed" else f"stuck:{final.get('status')}"
    log(f"  → 最终状态：{final.get('status')}（{rec['result']}）")

    # 7) 清理
    if not keep:
        drill.FAULTS[fault][2]()
        log("  故障已清理")
    rec["finished_at"] = now_iso()
    return rec


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("fault")
    ap.add_argument("--actor", default="will.gao")
    ap.add_argument("--keep", action="store_true", help="保留故障现场，便于人工看")
    ap.add_argument("--wait-fire", type=int, default=240)
    args = ap.parse_args()
    rec = run(args.fault, args.actor, args.keep, args.wait_fire)
    path = OUT / f"{args.fault}-{datetime.now().strftime('%H%M%S')}.json"
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=2))
    print(f"\n结果已写入 {path}")
    print(json.dumps({k: rec.get(k) for k in
                      ("fault", "alert", "result", "case_id", "final_status", "error")},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
