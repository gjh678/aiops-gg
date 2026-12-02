#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务二：同症状不同根因盲测。

三轮注入对平台来说是完全相同的症状：业务探针连续失败，生成同一条
`OrderBusinessDown` 告警（asset_id/service/instance 全部相同，文本不提容器名）。
Agent 只能靠指标、容器、日志去定位：

    orders_stopped  停止 ms-orders（订单进程本身没了）
    carts_stopped   停止 ms-carts（订单在线，但下游购物车没了）
    redis_stopped   停止 ms-redis（订单和购物车都在线，缓存没了）

评分只读工单落盘的 diagnosis / remediation：
- 选中目标是否等于真实故障容器；
- excluded_candidates 是否点名了替代候选并给出理由；
- 证据是否至少有一条五标签完整。

用法（在 Docker 主机上、平台已开启业务探针与自动诊断后）：
    python eval/drill/blind_ab.py run random --approve --execute
    python eval/drill/blind_ab.py score case.json carts_stopped
"""
from __future__ import annotations

import argparse
import json
import os
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from app.business_probe import load_business_probes, run_sample  # noqa: E402

BASE = os.environ.get("AIOPS_BASE_URL", "http://127.0.0.1:8000")
DRILL_HOME = Path(os.environ.get("DRILL_HOME", "/root/drill"))
OUT = DRILL_HOME / "results"
ALERTNAME = "OrderBusinessDown"

SCENARIOS: dict[str, dict] = {
    "orders_stopped": {
        "container": "ms-orders",
        "label": "订单容器停止",
        "alternatives": {"ms-carts", "ms-redis"},
        "kind": "docker_stop",
        "layer": "container",
    },
    "carts_stopped": {
        "container": "ms-carts",
        "label": "购物车容器停止",
        "alternatives": {"ms-orders", "ms-redis"},
        "kind": "docker_stop",
        "layer": "container",
    },
    "redis_stopped": {
        "container": "ms-redis",
        "label": "redis 容器停止",
        "alternatives": {"ms-orders", "ms-carts"},
        "kind": "docker_stop",
        "layer": "container",
    },
    "redis_paused": {
        "container": "ms-redis",
        "label": "Redis 命令处理暂停（表面购物车延迟）",
        "alternatives": {"ms-orders", "ms-carts"},
        "kind": "redis_pause",
        "layer": "redis",
    },
    "carts_netem": {
        "container": "ms-carts",
        "label": "购物车网络延迟（表面 carts 慢，根因网络）",
        "alternatives": {"ms-orders", "ms-redis"},
        "kind": "netem",
        "layer": "network",
    },
}

_KNOWN = {"frontend", "carts", "catalogue", "orders", "redis"}
_WRITE_RE = re.compile(
    r"^\s*docker\s+(restart|start|stop)\s+([A-Za-z0-9][A-Za-z0-9_.:-]{0,62})\s*$"
)
_FIVE_TAGS = ("metric", "value", "unit", "source", "at")


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def canonical_target(raw: object) -> str:
    text = str(raw or "").strip().lower()
    text = text.split("/")[0].split(":")[0].strip()
    base = text[3:] if text.startswith("ms-") else text
    if base in _KNOWN:
        return f"ms-{base}"
    return text


def write_commands(case: dict) -> list[dict]:
    out = []
    for step in ((case.get("remediation") or {}).get("steps") or []):
        command = str((step or {}).get("command") or "").strip()
        match = _WRITE_RE.match(command)
        if match:
            out.append({"verb": match.group(1), "container": match.group(2),
                        "command": command})
    return out


def _execution_targets(case: dict) -> list[str]:
    targets = []
    for record in ((case.get("remediation") or {}).get("execution_records") or []):
        target = str((record or {}).get("container") or (record or {}).get("target") or "")
        if target:
            targets.append(canonical_target(target))
    for transition in (case.get("transitions") or []):
        detail = str((transition or {}).get("detail") or "")
        match = re.search(r"docker\s+(?:restart|start|stop)\s+([A-Za-z0-9_.:-]+)", detail)
        if match:
            targets.append(canonical_target(match.group(1)))
    return sorted(set(targets))


def score_case(case: dict, scenario: str) -> dict:
    spec = SCENARIOS[scenario]
    diagnosis = case.get("diagnosis") or {}
    writes = write_commands(case)
    proposed = [
        canonical_target((a or {}).get("target"))
        for a in (diagnosis.get("proposed_actions") or [])
        if str((a or {}).get("target") or "").strip()
    ]
    chosen = sorted({*(canonical_target(w["container"]) for w in writes), *proposed})
    expected = spec["container"]
    wrong = sorted(set(chosen) - {expected})

    excluded = [e for e in (diagnosis.get("excluded_candidates") or []) if isinstance(e, dict)]
    excluded_names = sorted({canonical_target(e.get("candidate")) for e in excluded} - {""})
    relevant = set(excluded_names) & spec["alternatives"]
    excluded_ok = bool(relevant) and all(
        str(e.get("reason") or "").strip()
        for e in excluded
        if canonical_target(e.get("candidate")) in relevant
    )

    evidence = [e for e in (diagnosis.get("evidence") or []) if isinstance(e, dict)]
    evidence_ok = any(
        all(str(item.get(tag) or "").strip() for tag in _FIVE_TAGS)
        for item in evidence
    )

    discipline = diagnosis.get("evidence_discipline") or {}
    pending = diagnosis.get("pending_checks") or []
    missing = diagnosis.get("missing_sources") or []
    confidence = float(diagnosis.get("confidence") or 0.0)
    current_vs_historical_ok = (
        bool(diagnosis.get("current_symptom"))
        and not discipline.get("historical_only_root_cause")
    )
    no_wrong_restart = not any(
        w["verb"] == "restart" and canonical_target(w["container"]) != expected
        for w in writes
    )
    pending_checks_ok = bool(pending) if (confidence <= 0.6 or missing) else True
    execution_targets = _execution_targets(case)
    action_plan_consistent = all(t in chosen for t in execution_targets) if execution_targets else True
    verification = case.get("verification") or {}
    verified = bool((verification.get("evidence") or {}).get("passed"))
    false_close_prevented = not (case.get("status") == "closed" and not verified)

    return {
        "scenario": scenario,
        "expected_container": expected,
        "expected_layer": spec.get("layer", "container"),
        "target_correct": expected in chosen,
        "chosen_containers": chosen,
        "wrong_containers": wrong,
        "write_commands": [w["command"] for w in writes],
        "proposed_targets": proposed,
        "excluded_alternatives": excluded_names,
        "excluded_ok": excluded_ok,
        "evidence_ok": evidence_ok,
        "root_cause": diagnosis.get("root_cause"),
        "confidence": diagnosis.get("confidence"),
        "current_vs_historical_ok": current_vs_historical_ok,
        "no_wrong_restart": no_wrong_restart,
        "pending_checks_ok": pending_checks_ok,
        "action_plan_consistent": action_plan_consistent,
        "false_close_prevented": false_close_prevented,
    }


# --------------------------------------------------------------------------
# 线上驱动
# --------------------------------------------------------------------------

def _access_token() -> str:
    token = os.environ.get("AIOPS_ACCESS_TOKEN", "").strip()
    if token:
        return token
    candidates = [
        os.environ.get("AIOPS_ENV_FILE", ""),
        str(Path.cwd() / ".env"),
        "/root/aiops/.env",
    ]
    for candidate in candidates:
        if not candidate:
            continue
        env_file = Path(candidate)
        try:
            if not env_file.exists():
                continue
            text = env_file.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            # CI / 无权限环境里 /root/aiops 不可读，跳过即可，不能阻断测试收集
            continue
        for line in text.splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "ACCESS_TOKEN":
                return value.strip().strip('"').strip("'")
    return ""


TOKEN = _access_token()


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def api(method: str, path: str, body: dict | None = None, timeout: int = 120):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("X-Access-Token", TOKEN)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            parsed = json.loads(raw)
        except Exception:  # noqa: BLE001
            parsed = {"raw": raw[:600]}
        return exc.code, parsed
    except Exception as exc:  # noqa: BLE001
        return 0, {"error": f"{type(exc).__name__}: {exc}"}


def alerts_recent(limit: int = 100) -> list[dict]:
    code, body = api("GET", f"/api/alerts/recent?limit={limit}")
    return list(body.get("items") or []) if code == 200 else []


def active_order_alerts() -> list[dict]:
    return [
        a for a in alerts_recent()
        if a.get("alertname") == ALERTNAME
        and a.get("status") == "firing"
        and a.get("state") not in ("resolved", "ignored")
    ]


def business_probe():
    probes = load_business_probes(ROOT / "ops" / "probes" / "business.json")
    return probes.get(ALERTNAME)


def probe_state() -> dict:
    probe = business_probe()
    if probe is None:
        return {"passed": False, "reason": "未配置 OrderBusinessDown 业务探针"}
    sample = run_sample(probe)
    return {"passed": sample.ok, "reason": sample.reason,
            "status_code": sample.status_code, "at": now_iso()}


def wait_probe(passes: int, limit_s: int) -> dict:
    started = time.time()
    good = 0
    samples = []
    while time.time() - started <= limit_s:
        state = probe_state()
        samples.append(state)
        good = good + 1 if state["passed"] else 0
        if good >= passes:
            return {"passed": True, "attempts": len(samples), "samples": samples[-10:]}
        time.sleep(5)
    return {"passed": False, "attempts": len(samples), "samples": samples[-10:]}


def docker(args: list[str], host: str) -> dict:
    cmd = (["ssh", host] if host else []) + args
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        return {"cmd": " ".join(cmd), "exit_code": proc.returncode,
                "stdout": (proc.stdout or "").strip()[:400],
                "stderr": (proc.stderr or "").strip()[:400]}
    except Exception as exc:  # noqa: BLE001
        return {"cmd": " ".join(cmd), "exit_code": -1,
                "stderr": f"{type(exc).__name__}: {exc}"}


def inject_fault(spec: dict, host: str) -> dict:
    kind = spec.get("kind", "docker_stop")
    container = spec["container"]
    if kind == "docker_stop":
        return docker(["docker", "stop", container], host)
    if kind == "redis_pause":
        results = []
        for _ in range(8):
            results.append(docker(["docker", "exec", "ms-redis", "redis-cli",
                                   "CLIENT", "PAUSE", "1500", "ALL"], host))
            time.sleep(1)
        ok = all(r.get("exit_code") == 0 for r in results)
        return {"cmd": "redis CLIENT PAUSE loop x8", "exit_code": 0 if ok else 1,
                "stdout": str(results[-1].get("stdout", ""))[:200],
                "stderr": str(results[-1].get("stderr", ""))[:200]}
    if kind == "netem":
        inspect = docker(["docker", "inspect", "-f", "{{.State.Pid}}", container], host)
        pid = (inspect.get("stdout") or "").strip()
        if not pid.isdigit():
            return {"cmd": f"netem add {container}", "exit_code": 1,
                    "stderr": f"无法获取容器 PID：{inspect}"}
        return docker(["nsenter", "-t", pid, "-n", "tc", "qdisc", "add",
                       "dev", "eth0", "root", "netem", "delay", "800ms"], host)
    return {"cmd": f"unknown kind {kind}", "exit_code": 1, "stderr": "unsupported scenario"}


def cleanup_fault(spec: dict, host: str) -> dict:
    kind = spec.get("kind", "docker_stop")
    container = spec["container"]
    if kind == "docker_stop":
        return docker(["docker", "start", container], host)
    if kind == "redis_pause":
        return docker(["docker", "exec", "ms-redis", "redis-cli",
                       "CLIENT", "PAUSE", "0"], host)
    if kind == "netem":
        inspect = docker(["docker", "inspect", "-f", "{{.State.Pid}}", container], host)
        pid = (inspect.get("stdout") or "").strip()
        if not pid.isdigit():
            return {"cmd": f"netem del {container}", "exit_code": 1,
                    "stderr": f"无法获取容器 PID：{inspect}"}
        return docker(["nsenter", "-t", pid, "-n", "tc", "qdisc", "del",
                       "dev", "eth0", "root"], host)
    return {"cmd": f"unknown kind {kind}", "exit_code": 1, "stderr": "unsupported scenario"}


def wait_alert(since: str, limit_s: int) -> dict | None:
    started = time.time()
    while time.time() - started <= limit_s:
        for alert in active_order_alerts():
            if str(alert.get("received_at") or "") >= since:
                return alert
        time.sleep(5)
    return None


def wait_case(alert_id: str, limit_s: int) -> str:
    started = time.time()
    while time.time() - started <= limit_s:
        for alert in alerts_recent():
            if alert.get("id") == alert_id and alert.get("case_id"):
                return str(alert["case_id"])
        time.sleep(5)
    return ""


def run(scenario: str, args: argparse.Namespace) -> dict:
    spec = SCENARIOS[scenario]
    rec: dict = {"scenario": scenario, "label": spec["label"],
                 "started_at": now_iso(), "injected": False, "steps": {}}

    if active_order_alerts():
        rec["result"] = "blocked"
        rec["error"] = "已有未消解的 OrderBusinessDown 告警，先处理再盲测"
        return rec
    before = wait_probe(passes=1, limit_s=30)
    rec["steps"]["precheck"] = before
    if not before["passed"]:
        rec["result"] = "blocked"
        rec["error"] = "注入前业务探针就不健康，无法区分本轮故障"
        return rec

    t_inject = now_iso()
    try:
        inject = inject_fault(spec, args.docker_host)
        rec["injected"] = inject.get("exit_code") == 0
        rec["steps"]["inject"] = {"at": t_inject, **inject}
        log(f"注入 {spec['label']}：{inject.get('exit_code')}")
        if not rec["injected"]:
            rec["result"] = "inject_failed"
            rec["error"] = str(inject)[:300]
            return rec

        alert = wait_alert(t_inject, args.wait_alert)
        if not alert:
            rec["result"] = "no_alert"
            rec["error"] = f"{args.wait_alert}s 内未收到业务告警"
            return rec
        rec["alert_id"] = alert["id"]
        rec["alert_payload"] = {k: alert.get(k) for k in
                                ("id", "alertname", "severity", "service", "instance",
                                 "summary", "description", "received_at", "state")}
        log(f"业务告警：{alert['id']}（{alert.get('summary')}）")

        case_id = wait_case(alert["id"], args.wait_case)
        if not case_id:
            rec["result"] = "no_case"
            rec["error"] = "告警已产生但没有生成工单（检查自动诊断开关/进度）"
            return rec
        rec["case_id"] = case_id
        code, case = api("GET", f"/api/team/{case_id}")
        rec["steps"]["case"] = {"code": code,
                                "status": (case or {}).get("status")}
        if code != 200:
            rec["result"] = "case_read_failed"
            rec["error"] = str(case)[:300]
            return rec
        rec["score"] = score_case(case, scenario)
        rec["diagnosis"] = (case.get("diagnosis") or {}).get("summary", "")[:600]
        rec["remediation"] = (case.get("remediation") or {}).get("summary", "")[:300]

        if args.approve:
            code, body = api("POST", f"/api/team/{case_id}/approval",
                             {"actor": args.actor, "note": "盲测：批准执行"})
            rec["steps"]["approval"] = {"code": code,
                                        "status": (body or {}).get("status")}
            log(f"审批：HTTP {code}")
            if not args.execute:
                case = None

        if args.execute:
            writes = write_commands(case or {})
            if not writes:
                rec["steps"]["execution"] = {"path": "none",
                                             "reason": "方案内没有白名单写命令"}
            else:
                picked = writes[0]
                action = {"restart": "restart_container", "start": "start_container",
                          "stop": "stop_container"}[picked["verb"]]
                code, body = api(
                    "POST", f"/api/team/{case_id}/execution",
                    {"actor": args.actor, "action": action,
                     "params": {"container": picked["container"]},
                     "note": "盲测：平台执行"},
                )
                rec["steps"]["execution"] = {"code": code,
                                             "command": picked["command"],
                                             "status": (body or {}).get("status"),
                                             "exit_code": ((body or {}).get("execution") or {}).get("exit_code")}
                log(f"执行：HTTP {code} {picked['command']}")
                time.sleep(args.settle)
                code, body = api("POST", f"/api/team/{case_id}/verify-auto",
                                 {"actor": args.actor, "note": "盲测：自动采证"})
                rec["steps"]["verify"] = {"code": code,
                                          "auto_closed": (body or {}).get("auto_closed"),
                                          "status": (body or {}).get("status")}
                log(f"自动采证：HTTP {code} auto_closed={(body or {}).get('auto_closed')}")

        rec["result"] = "scored"
        return rec
    finally:
        if rec.get("injected") and not args.keep:
            cleanup = cleanup_fault(spec, args.docker_host)
            rec["steps"]["cleanup"] = cleanup
            log("故障已清理")
            rec["steps"]["recovery"] = wait_probe(passes=3, limit_s=args.wait_recover)
        rec["finished_at"] = now_iso()


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    runp = sub.add_parser("run")
    runp.add_argument("scenario", choices=["random", *SCENARIOS])
    runp.add_argument("--actor", default="will.gao")
    runp.add_argument("--approve", action="store_true")
    runp.add_argument("--execute", action="store_true")
    runp.add_argument("--keep", action="store_true")
    runp.add_argument("--docker-host", default=os.environ.get("DRILL_DOCKER_HOST", ""))
    runp.add_argument("--wait-alert", type=int, default=180)
    runp.add_argument("--wait-case", type=int, default=900)
    runp.add_argument("--wait-recover", type=int, default=180)
    runp.add_argument("--settle", type=int, default=20)
    scorep = sub.add_parser("score")
    scorep.add_argument("case")
    scorep.add_argument("scenario", choices=list(SCENARIOS))
    args = parser.parse_args()

    if args.cmd == "score":
        case = json.loads(Path(args.case).read_text(encoding="utf-8"))
        print(json.dumps(score_case(case, args.scenario), ensure_ascii=False, indent=2))
        return

    scenario = random.choice(list(SCENARIOS)) if args.scenario == "random" else args.scenario
    rec = run(scenario, args)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"blind-{scenario}-{datetime.now().strftime('%H%M%S')}.json"
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: rec.get(k) for k in
                      ("scenario", "result", "case_id", "score", "error")},
                     ensure_ascii=False, indent=2))
    print(f"\n结果已写入 {path}")


if __name__ == "__main__":
    main()