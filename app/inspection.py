# -*- coding: utf-8 -*-
"""P0 · 独立服务器巡检与日报。

边界：
- 不依赖 Supervisor、三岗 Agent 或 LLM；
- 每次巡检先落执行尝试，再生成当前生效日报；
- 唯一业务键是 ``scope + window_date + task_type``，重复执行只更新当前日报；
- 观测缺失（missing）和探测异常（anomaly）分开，不能把无样本当成健康；
- 模型摘要是可选增强，模型不可用时仍然生成确定性日报。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import subprocess
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from app.capacity import forecast_disks

DEFAULT_TASK_TYPE = "daily_inspection"
DEFAULT_TIMEZONE = "Asia/Shanghai"


def _now(tz: ZoneInfo) -> datetime:
    return datetime.now(tz)


def _parse_now(now: datetime | None, tz: ZoneInfo) -> datetime:
    if now is None:
        return _now(tz)
    if now.tzinfo is None:
        return now.replace(tzinfo=tz)
    return now.astimezone(tz)


def load_scope(path: str | Path) -> dict[str, Any]:
    """读取并校验巡检范围。范围必须在启动前冻结。"""
    scope_path = Path(path)
    try:
        data = json.loads(scope_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ValueError(f"无法读取巡检范围 {scope_path}: {exc}") from exc
    if not isinstance(data, dict) or not str(data.get("scope") or "").strip():
        raise ValueError("巡检范围缺少 scope")
    checks = data.get("checks")
    if not isinstance(checks, list) or not checks:
        raise ValueError("巡检范围至少需要一个 check")
    seen: set[str] = set()
    for check in checks:
        if not isinstance(check, dict):
            raise ValueError("check 必须是对象")
        check_id = str(check.get("id") or "").strip()
        if not check_id or check_id in seen:
            raise ValueError(f"check id 为空或重复: {check_id!r}")
        seen.add(check_id)
        kind = str(check.get("type") or "").strip()
        if kind not in {"http", "prometheus", "docker"}:
            raise ValueError(f"不支持的 check type: {kind!r}")
        if kind == "http" and not str(check.get("target") or "").strip():
            raise ValueError(f"HTTP check 缺少 target: {check_id}")
        if kind == "prometheus" and not str(check.get("query") or "").strip():
            raise ValueError(f"Prometheus check 缺少 query: {check_id}")
        if kind == "docker" and not str(check.get("target") or "").strip():
            raise ValueError(f"Docker check 缺少 target: {check_id}")
    return data


@dataclass
class ProbeResult:
    status: str  # healthy | anomaly | missing
    detail: str
    duration_ms: int = 0


def _http_probe(check: dict[str, Any], timeout_s: float) -> ProbeResult:
    started = time.perf_counter()
    expected = int(check.get("expected_status", 200))
    try:
        req = Request(
            str(check["target"]),
            headers={"User-Agent": "aiops-p0-inspection/1.0"},
        )
        with urlopen(req, timeout=timeout_s) as resp:
            code = int(getattr(resp, "status", 0))
        ms = int((time.perf_counter() - started) * 1000)
        if code == expected:
            return ProbeResult("healthy", f"HTTP {code}", ms)
        return ProbeResult("anomaly", f"HTTP {code}，期望 {expected}", ms)
    except HTTPError as exc:
        ms = int((time.perf_counter() - started) * 1000)
        return ProbeResult("anomaly", f"HTTP {exc.code}，期望 {expected}", ms)
    except (URLError, TimeoutError, OSError) as exc:
        ms = int((time.perf_counter() - started) * 1000)
        return ProbeResult("anomaly", f"HTTP 探测失败: {type(exc).__name__}: {exc}", ms)


def _prometheus_query(check: dict[str, Any], timeout_s: float) -> ProbeResult:
    started = time.perf_counter()
    query = str(check["query"])
    base = str(check.get("prometheus_url") or "http://127.0.0.1:9090").rstrip("/")
    expected = str(check.get("expected") or "nonempty")
    try:
        url = f"{base}/api/v1/query?{urlencode({'query': query})}"
        with urlopen(url, timeout=timeout_s) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - 采集端不可用属于观测缺失
        ms = int((time.perf_counter() - started) * 1000)
        return ProbeResult("missing", f"Prometheus 查询不可用: {type(exc).__name__}: {exc}", ms)

    result = (payload.get("data") or {}).get("result") or []
    ms = int((time.perf_counter() - started) * 1000)
    if not result:
        return ProbeResult("missing", "查询无样本", ms)
    raw = (result[0].get("value") or [None, ""])[1]
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return ProbeResult("missing", f"样本值不可解析: {raw!r}", ms)
    if expected == "nonempty":
        return ProbeResult("healthy", f"value={value:g}", ms)
    if expected.startswith("=="):
        ok = value == float(expected[2:])
    elif expected.startswith(">"):
        ok = value > float(expected[1:])
    elif expected.startswith("<"):
        ok = value < float(expected[1:])
    else:
        return ProbeResult("missing", f"未知 expected: {expected}", ms)
    if ok:
        return ProbeResult("healthy", f"value={value:g}", ms)
    return ProbeResult("anomaly", f"value={value:g}，期望 {expected}", ms)


def _docker_probe(check: dict[str, Any], timeout_s: float) -> ProbeResult:
    started = time.perf_counter()
    name = str(check["target"])
    try:
        proc = subprocess.run(
            ["docker", "inspect", "--format", "{{.State.Running}}", name],
            text=True,
            capture_output=True,
            timeout=timeout_s,
        )
    except FileNotFoundError:
        ms = int((time.perf_counter() - started) * 1000)
        return ProbeResult("missing", "Docker CLI 不可用", ms)
    except subprocess.TimeoutExpired:
        ms = int((time.perf_counter() - started) * 1000)
        return ProbeResult("missing", "docker inspect 超时", ms)
    ms = int((time.perf_counter() - started) * 1000)
    if proc.returncode != 0:
        error = (proc.stderr or proc.stdout or "inspect 失败").strip()[:300]
        # 容器不存在是已观测到的异常；CLI/守护进程不可用才是观测缺失
        if "No such object" in error or "No such container" in error:
            return ProbeResult("anomaly", error, ms)
        return ProbeResult("missing", error, ms)
    running = (proc.stdout or "").strip().lower() == "true"
    return ProbeResult("healthy" if running else "anomaly", f"running={running}", ms)


def _run_check(check: dict[str, Any], timeout_s: float) -> ProbeResult:
    kind = str(check.get("type"))
    if kind == "http":
        return _http_probe(check, timeout_s)
    if kind == "prometheus":
        return _prometheus_query(check, timeout_s)
    if kind == "docker":
        return _docker_probe(check, timeout_s)
    return ProbeResult("missing", f"不支持的 check type: {kind}")


def _evidence_id(scope_id: str, check_id: str, observed_at: str, result: ProbeResult) -> str:
    raw = f"{scope_id}|{check_id}|{observed_at}|{result.status}|{result.detail}"
    return "ev-" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _plain_explanation(check: dict[str, Any], result: ProbeResult) -> str:
    """把检查结果翻译成值班人员能直接理解的一句话，不做根因推断。"""
    kind = str(check.get("type"))
    asset = str(check.get("asset") or check["id"])

    if kind == "prometheus":
        if result.status == "healthy":
            return f"监控已采集到 {asset}，服务可见"
        if result.status == "anomaly":
            return f"{asset} 的监控指标异常"
        return f"监控里没有 {asset} 的数据，无法判断"

    if kind == "http":
        if result.status == "healthy":
            return f"{asset} 的 HTTP 入口能打开，不代表业务功能一定正常"
        if result.status == "anomaly":
            if "HTTP 5" in result.detail:
                return f"{asset} 的接口报错，页面或请求可能失败"
            return f"{asset} 的接口打不开或返回异常"
        return f"没有拿到 {asset} 的 HTTP 结果，无法判断"

    if kind == "docker":
        if result.status == "healthy":
            return f"{asset} 容器正在运行"
        if result.status == "anomaly":
            return f"{asset} 容器存在，但没有运行"
        return f"没找到 {asset} 容器，无法判断"

    return f"{asset} 检查结果：{result.detail}"


def _build_report(
    *,
    scope: dict[str, Any],
    window_date: str,
    task_id: str,
    attempt: int,
    task_type: str,
    checks: list[dict[str, Any]],
    generated_at: str,
) -> dict[str, Any]:
    denominator = len(checks)
    healthy = [c for c in checks if c["status"] == "healthy"]
    anomalies = [c for c in checks if c["status"] == "anomaly"]
    missing = [c for c in checks if c["status"] == "missing"]
    numerator = len(healthy) + len(anomalies)
    scope_id = str(scope["scope"])
    unobservable = sorted({str(c.get("asset") or c["id"]) for c in missing})
    summary = (
        f"{scope_id} {window_date}: 覆盖 {numerator}/{denominator}，"
        f"正常 {len(healthy)}，异常 {len(anomalies)}，观测缺失 {len(missing)}。"
    )
    if missing:
        summary += " 缺失对象: " + ", ".join(unobservable[:8])
    report = {
        "report_id": "rpt-" + hashlib.sha256(
            f"{scope_id}|{window_date}|{task_type}".encode("utf-8")
        ).hexdigest()[:12],
        "scope": scope_id,
        "window_date": window_date,
        "task_type": task_type,
        "task_id": task_id,
        "attempt": attempt,
        "generated_at": generated_at,
        "coverage": {
            "numerator": numerator,
            "denominator": denominator,
            "ratio": round(numerator / denominator, 4) if denominator else 0.0,
        },
        "healthy_count": len(healthy),
        "anomaly_count": len(anomalies),
        "missing_count": len(missing),
        "unobservable_assets": unobservable,
        "model_status": "fallback",
        "summary": summary,
        "checks": checks,
    }
    return report


def _report_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# 巡检日报 · {report['scope']} · {report['window_date']}",
        "",
        f"- 任务：`{report['task_id']}`（第 {report['attempt']} 次尝试）",
        f"- 生成时间：{report['generated_at']}",
        f"- 覆盖率：{report['coverage']['numerator']}/{report['coverage']['denominator']}",
        f"- 正常：{report['healthy_count']}，异常：{report['anomaly_count']}，观测缺失：{report['missing_count']}",
        f"- 模型摘要：{report['model_status']}（未生成 AI 摘要时仍发布确定性数据）",
        "",
        "## 检查明细",
        "",
        "| 检查 | 资产 | 状态 | 通俗说明 | 详情 | 证据 |",
        "|---|---|---|---|---|---|",
    ]
    for c in report["checks"]:
        lines.append(
            f"| {c['id']} | {c.get('asset') or '-'} | {c['status']} | "
            f"{str(c.get('plain') or '-').replace('|', '/')[:180]} | "
            f"{str(c['detail']).replace('|', '/')[:180]} | `{c['evidence_id']}` |"
        )
    if report["unobservable_assets"]:
        lines += ["", "## 观测缺失", "", ", ".join(report["unobservable_assets"])]
    capacity = report.get("capacity") or {}
    if capacity:
        lines += ["", "## 容量预测", ""]
        lines.append(f"- 数据状态：{capacity.get('data_status', 'missing')}")
        if capacity.get("error"):
            lines.append(f"- 错误：{capacity['error']}")
        else:
            lines.append(f"- 预测窗口：{capacity.get('horizon_days', 7)} 天")
            for item in capacity.get("items", [])[:10]:
                lines.append(
                    f"- {item.get('mountpoint', '-')}（{item.get('device', '-')}）："
                    f"已用 {item.get('used_percent', '—')}%，"
                    f"预计 {item.get('days_to_full', '—')} 天，"
                    f"{item.get('severity', 'unknown')}"
                )
    lines += ["", "## 说明", "", report["summary"], ""]
    return "\n".join(lines)


_SCHEMA = """
CREATE TABLE IF NOT EXISTS inspection_attempts (
    task_id       TEXT PRIMARY KEY,
    scope         TEXT NOT NULL,
    window_date   TEXT NOT NULL,
    task_type     TEXT NOT NULL,
    attempt       INTEGER NOT NULL,
    status        TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT NOT NULL DEFAULT '',
    failure       TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_attempts_scope_window
    ON inspection_attempts(scope, window_date, task_type, attempt);
CREATE TABLE IF NOT EXISTS inspection_reports (
    report_id              TEXT PRIMARY KEY,
    scope                  TEXT NOT NULL,
    window_date            TEXT NOT NULL,
    task_type              TEXT NOT NULL,
    task_id                TEXT NOT NULL,
    attempt                INTEGER NOT NULL,
    generated_at           TEXT NOT NULL,
    coverage_numerator     INTEGER NOT NULL,
    coverage_denominator   INTEGER NOT NULL,
    healthy_count          INTEGER NOT NULL,
    anomaly_count          INTEGER NOT NULL,
    missing_count          INTEGER NOT NULL,
    unobservable_assets    TEXT NOT NULL DEFAULT '[]',
    model_status           TEXT NOT NULL,
    summary                TEXT NOT NULL,
    report_json            TEXT NOT NULL,
    report_markdown_path   TEXT NOT NULL DEFAULT ''
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_reports_business_key
    ON inspection_reports(scope, window_date, task_type);
"""


class InspectionStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(_SCHEMA)
            c.execute("PRAGMA journal_mode=WAL")

    def _conn(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.path, timeout=10)
        c.row_factory = sqlite3.Row
        return c

    def start_attempt(self, scope: str, window_date: str, task_type: str, started_at: str) -> dict[str, Any]:
        with self._conn() as c:
            row = c.execute(
                "SELECT COALESCE(MAX(attempt), 0) AS n FROM inspection_attempts "
                "WHERE scope=? AND window_date=? AND task_type=?",
                (scope, window_date, task_type),
            ).fetchone()
            attempt = int(row["n"]) + 1
            task_id = "task-" + uuid.uuid4().hex[:12]
            c.execute(
                "INSERT INTO inspection_attempts(task_id,scope,window_date,task_type,attempt,status,started_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (task_id, scope, window_date, task_type, attempt, "running", started_at),
            )
            return {"task_id": task_id, "attempt": attempt}

    def finish_attempt(self, task_id: str, status: str, *, failure: str = "") -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE inspection_attempts SET status=?, finished_at=?, failure=? WHERE task_id=?",
                (status, datetime.now().astimezone().isoformat(timespec="seconds"), failure[:1000], task_id),
            )

    def save_report(self, report: dict[str, Any], markdown_path: str = "") -> dict[str, Any]:
        json_text = json.dumps(report, ensure_ascii=False, separators=(",", ":"))
        with self._conn() as c:
            existing = c.execute(
                "SELECT report_id FROM inspection_reports WHERE scope=? AND window_date=? AND task_type=?",
                (report["scope"], report["window_date"], report["task_type"]),
            ).fetchone()
            if existing:
                report_id = existing["report_id"]
                c.execute(
                    """UPDATE inspection_reports SET task_id=?, attempt=?, generated_at=?,
                       coverage_numerator=?, coverage_denominator=?, healthy_count=?, anomaly_count=?,
                       missing_count=?, unobservable_assets=?, model_status=?, summary=?,
                       report_json=?, report_markdown_path=? WHERE report_id=?""",
                    (
                        report["task_id"], report["attempt"], report["generated_at"],
                        report["coverage"]["numerator"], report["coverage"]["denominator"],
                        report["healthy_count"], report["anomaly_count"], report["missing_count"],
                        json.dumps(report["unobservable_assets"], ensure_ascii=False),
                        report["model_status"], report["summary"], json_text, markdown_path, report_id,
                    ),
                )
            else:
                report_id = report["report_id"]
                c.execute(
                    """INSERT INTO inspection_reports(
                       report_id,scope,window_date,task_type,task_id,attempt,generated_at,
                       coverage_numerator,coverage_denominator,healthy_count,anomaly_count,
                       missing_count,unobservable_assets,model_status,summary,report_json,
                       report_markdown_path) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        report_id, report["scope"], report["window_date"], report["task_type"],
                        report["task_id"], report["attempt"], report["generated_at"],
                        report["coverage"]["numerator"], report["coverage"]["denominator"],
                        report["healthy_count"], report["anomaly_count"], report["missing_count"],
                        json.dumps(report["unobservable_assets"], ensure_ascii=False),
                        report["model_status"], report["summary"], json_text, markdown_path,
                    ),
                )
        report["report_id"] = report_id
        return report

    def list_reports(self, *, scope: str = "", limit: int = 30) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        with self._conn() as c:
            if scope:
                rows = c.execute(
                    "SELECT * FROM inspection_reports WHERE scope=? ORDER BY generated_at DESC LIMIT ?",
                    (scope, limit),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM inspection_reports ORDER BY generated_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["report_json"] = json.loads(item["report_json"])
            item["unobservable_assets"] = json.loads(item["unobservable_assets"])
            out.append(item)
        return out

    def get_report(self, report_id: str) -> dict[str, Any] | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM inspection_reports WHERE report_id=?", (report_id,)
            ).fetchone()
        if not row:
            return None
        item = dict(row)
        item["report_json"] = json.loads(item["report_json"])
        item["unobservable_assets"] = json.loads(item["unobservable_assets"])
        return item

    def attempts(self, *, scope: str = "", window_date: str = "", limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit), 200))
        with self._conn() as c:
            if scope and window_date:
                rows = c.execute(
                    "SELECT * FROM inspection_attempts WHERE scope=? AND window_date=? "
                    "ORDER BY attempt DESC LIMIT ?",
                    (scope, window_date, limit),
                ).fetchall()
            elif scope:
                rows = c.execute(
                    "SELECT * FROM inspection_attempts WHERE scope=? ORDER BY started_at DESC LIMIT ?",
                    (scope, limit),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT * FROM inspection_attempts ORDER BY started_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [dict(r) for r in rows]


def run_inspection(
    *,
    scope_path: str | Path,
    db_path: str | Path,
    report_dir: str | Path,
    window_date: str | None = None,
    task_type: str = DEFAULT_TASK_TYPE,
    timeout_s: float = 10.0,
    now: datetime | None = None,
    include_capacity: bool = False,
) -> dict[str, Any]:
    """执行一次巡检。任务失败会留失败尝试；成功会生成/更新同窗口当前日报。"""
    scope = load_scope(scope_path)
    scope_id = str(scope["scope"])
    tz = ZoneInfo(str(scope.get("timezone") or DEFAULT_TIMEZONE))
    current = _parse_now(now, tz)
    window_date = window_date or current.date().isoformat()
    store = InspectionStore(db_path)
    started_at = current.isoformat(timespec="seconds")
    attempt_info = store.start_attempt(scope_id, window_date, task_type, started_at)
    try:
        results: list[dict[str, Any]] = []
        for check in scope["checks"]:
            observed = _now(tz).isoformat(timespec="seconds")
            result = _run_check(check, timeout_s)
            item = dict(check)
            item.update({
                "asset": str(check.get("asset") or check["id"]),
                "observed_at": observed,
                "status": result.status,
                "detail": result.detail,
                "plain": _plain_explanation(check, result),
                "duration_ms": result.duration_ms,
                "evidence_id": _evidence_id(scope_id, str(check["id"]), observed, result),
            })
            results.append(item)

        report = _build_report(
            scope=scope,
            window_date=window_date,
            task_id=attempt_info["task_id"],
            attempt=attempt_info["attempt"],
            task_type=task_type,
            checks=results,
            generated_at=_now(tz).isoformat(timespec="seconds"),
        )
        if include_capacity:
            try:
                report["capacity"] = forecast_disks(horizon_days=7)
            except Exception as exc:  # noqa: BLE001 - 容量查询失败不能拖垮巡检
                report["capacity"] = {
                    "data_status": "missing",
                    "error": f"{type(exc).__name__}: {exc}",
                    "items": [],
                    "warning_count": 0,
                }
        report_dir = Path(report_dir)
        report_dir.mkdir(parents=True, exist_ok=True)
        safe_scope = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in scope_id)
        markdown_path = report_dir / f"{safe_scope}-{window_date}.md"
        markdown_path.write_text(_report_markdown(report), encoding="utf-8")
        report = store.save_report(report, str(markdown_path))
        report["report_path"] = str(markdown_path)
        store.finish_attempt(attempt_info["task_id"], "success")
        return report
    except Exception as exc:
        store.finish_attempt(attempt_info["task_id"], "failed", failure=f"{type(exc).__name__}: {exc}")
        raise


class InspectionScheduler:
    """独立巡检调度器；不随 FastAPI worker 启动。"""

    def __init__(
        self,
        *,
        scope_path: str | Path,
        db_path: str | Path,
        report_dir: str | Path,
        daily_at: str = "08:30",
        interval_s: float = 30.0,
        timeout_s: float = 10.0,
        task_type: str = DEFAULT_TASK_TYPE,
        include_capacity: bool = False,
    ) -> None:
        self.scope_path = str(scope_path)
        self.db_path = str(db_path)
        self.report_dir = str(report_dir)
        self.daily_at = daily_at
        self.interval_s = max(5.0, float(interval_s))
        self.timeout_s = timeout_s
        self.task_type = task_type
        self.include_capacity = include_capacity
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.last_error = ""
        self.last_run_date = ""

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def should_run(self, now: datetime) -> bool:
        local = now.astimezone()
        if local.date().isoformat() == self.last_run_date:
            return False
        try:
            hh, mm = (int(x) for x in self.daily_at.split(":", 1))
        except Exception:  # noqa: BLE001
            hh, mm = 8, 30
        return (local.hour, local.minute) >= (hh, mm)

    async def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None

    async def run_once(self, now: datetime | None = None) -> dict[str, Any]:
        result = await asyncio.to_thread(
            run_inspection,
            scope_path=self.scope_path,
            db_path=self.db_path,
            report_dir=self.report_dir,
            window_date=(now or _now(ZoneInfo(DEFAULT_TIMEZONE))).date().isoformat(),
            task_type=self.task_type,
            timeout_s=self.timeout_s,
            now=now,
            include_capacity=self.include_capacity,
        )
        self.last_run_date = (now or _now(ZoneInfo(DEFAULT_TIMEZONE))).date().isoformat()
        return result

    async def _loop(self) -> None:
        tz = ZoneInfo(DEFAULT_TIMEZONE)
        while not self._stop.is_set():
            try:
                now = _now(tz)
                if self.should_run(now):
                    await self.run_once(now)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - 调度循环不能因单次失败退出
                self.last_error = f"{type(exc).__name__}: {exc}"
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval_s)
            except asyncio.TimeoutError:
                pass

    def status(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "daily_at": self.daily_at,
            "last_run_date": self.last_run_date,
            "last_error": self.last_error,
        }
