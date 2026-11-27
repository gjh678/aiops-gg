# -*- coding: utf-8 -*-
"""业务恢复探针：验「下单链路是否真的可用」，不验 HTTP 200。

告警里的 20 多个探针都是基础设施指标（CPU、磁盘、up）。
它们能说明「机器/容器还在」，不能说明「用户下单会不会失败」。
本模块直接请求业务端点，并对返回 JSON 做断言：

    HTTP 200 + {"status": "degraded"}   → 失败（这是任务一的关键反例）
    HTTP 200 + {"status": "ok", "deps": {"...": {"ok": true}}} → 通过

判定口径是「同一探针连续 N 次通过」（默认 3 次），单次成功不关单。
配置放在 ops/probes/business.json，新增业务探针不用改代码。
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_CONFIG_PATH = "ops/probes/business.json"
_BODY_LIMIT = 400


@dataclass(frozen=True)
class BusinessProbe:
    alertname: str
    url: str
    name: str = ""
    expect: dict[str, Any] = field(default_factory=dict)
    require_nonempty: tuple[str, ...] = ()
    all_true: tuple[str, ...] = ()
    min_samples: int = 3
    interval_s: float = 5.0
    max_wait_s: float = 60.0
    timeout_s: float = 3.0
    expected_status: int = 200
    description: str = ""
    labels: dict[str, str] = field(default_factory=dict)
    summary: str = ""
    alert_description: str = ""


@dataclass
class BusinessSample:
    ok: bool
    reason: str
    status_code: int | None = None
    latency_ms: float = 0.0
    checks: list[dict[str, Any]] = field(default_factory=list)
    body_excerpt: str = ""
    at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "status_code": self.status_code,
            "latency_ms": round(self.latency_ms, 1),
            "checks": self.checks,
            "body": self.body_excerpt,
            "at": self.at,
        }


_MISSING = object()


def _collect(node: Any, path: str) -> list[Any]:
    """按点路径取值；`*` 展开 dict 的所有值或 list 的所有元素。"""
    current = [node]
    for part in path.split("."):
        nxt: list[Any] = []
        for item in current:
            if part == "*":
                if isinstance(item, dict):
                    nxt.extend(item.values())
                elif isinstance(item, list):
                    nxt.extend(item)
            elif isinstance(item, dict) and part in item:
                nxt.append(item[part])
        current = nxt
        if not current:
            break
    return current


def _show(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return text[:120]


def _excerpt(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = repr(value)
    return text[:_BODY_LIMIT]


def evaluate_payload(
    payload: dict[str, Any], probe: BusinessProbe
) -> tuple[bool, list[dict[str, Any]], str]:
    """对业务响应做确定性断言，返回 (是否通过, 断言明细, 人话原因)。"""
    checks: list[dict[str, Any]] = []

    for path, expected in probe.expect.items():
        values = _collect(payload, path)
        actual: Any = values[0] if len(values) == 1 else (values or _MISSING)
        ok = actual is not _MISSING and actual == expected
        checks.append({
            "path": path,
            "expected": expected,
            "actual": None if actual is _MISSING else actual,
            "ok": ok,
        })

    for path in probe.require_nonempty:
        values = _collect(payload, path)
        ok = bool(values) and any(bool(v) for v in values)
        checks.append({
            "path": path,
            "expected": "non-empty",
            "actual": None if not values else values[0],
            "ok": ok,
        })

    for path in probe.all_true:
        values = _collect(payload, path)
        ok = bool(values) and all(v is True for v in values)
        checks.append({
            "path": path,
            "expected": True,
            "actual": values or None,
            "ok": ok,
        })

    failed = [c for c in checks if not c["ok"]]
    if failed:
        detail = "; ".join(
            f"{c['path']} 期望 {_show(c['expected'])} 实际 {_show(c['actual'])}"
            for c in failed[:4]
        )
        return False, checks, f"业务断言未通过：{detail}"
    return True, checks, f"业务结果符合预期（{len(checks)} 项断言通过）"


def run_sample(probe: BusinessProbe) -> BusinessSample:
    """同步执行一次业务请求；网络/解析失败一律按「未恢复」处理。"""
    started = time.perf_counter()
    at = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    req = Request(
        probe.url,
        headers={"User-Agent": "aiops-business-probe/1.0", "Accept": "application/json"},
    )
    try:
        with urlopen(req, timeout=probe.timeout_s) as resp:
            status = int(getattr(resp, "status", 0))
            raw = resp.read(64 * 1024)
    except HTTPError as exc:
        latency = (time.perf_counter() - started) * 1000
        try:
            body = _excerpt(exc.read(512).decode("utf-8", errors="replace"))
        except Exception:  # noqa: BLE001 - 读错误响应体失败不影响判定
            body = ""
        return BusinessSample(
            ok=False,
            reason=f"HTTP {exc.code}，期望 {probe.expected_status}",
            status_code=exc.code,
            latency_ms=latency,
            body_excerpt=body,
            at=at,
        )
    except (URLError, TimeoutError, OSError) as exc:
        latency = (time.perf_counter() - started) * 1000
        return BusinessSample(
            ok=False,
            reason=f"业务请求失败：{type(exc).__name__}: {exc}",
            latency_ms=latency,
            at=at,
        )

    latency = (time.perf_counter() - started) * 1000
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return BusinessSample(
            ok=False,
            reason="响应不是合法 JSON",
            status_code=status,
            latency_ms=latency,
            body_excerpt=raw[: _BODY_LIMIT].decode("utf-8", errors="replace"),
            at=at,
        )

    if status != probe.expected_status:
        return BusinessSample(
            ok=False,
            reason=f"HTTP {status}，期望 {probe.expected_status}",
            status_code=status,
            latency_ms=latency,
            body_excerpt=_excerpt(payload),
            at=at,
        )

    if not isinstance(payload, dict):
        return BusinessSample(
            ok=False,
            reason="响应 JSON 不是对象",
            status_code=status,
            latency_ms=latency,
            body_excerpt=_excerpt(payload),
            at=at,
        )

    ok, checks, reason = evaluate_payload(payload, probe)
    return BusinessSample(
        ok=ok,
        reason=reason,
        status_code=status,
        latency_ms=latency,
        checks=checks,
        body_excerpt=_excerpt(payload),
        at=at,
    )


def load_business_probes(path: str | Path | None = None) -> dict[str, BusinessProbe]:
    """读取业务探针配置；文件损坏或单条不合法都只跳过，绝不放宽恢复判定。"""
    if path is None:
        path = os.environ.get("AIOPS_BUSINESS_PROBES_PATH") or DEFAULT_CONFIG_PATH
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = data.get("probes") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return {}

    probes: dict[str, BusinessProbe] = {}
    for item in entries:
        if not isinstance(item, dict):
            continue
        alertname = str(item.get("alertname") or "").strip()
        url = str(item.get("url") or "").strip()
        if not alertname or not url:
            continue
        try:
            probe = BusinessProbe(
                alertname=alertname,
                url=url,
                name=str(item.get("name") or alertname),
                expect=dict(item.get("expect") or {}),
                require_nonempty=tuple(str(x) for x in item.get("require_nonempty") or ()),
                all_true=tuple(str(x) for x in item.get("all_true") or ()),
                min_samples=max(1, int(item.get("min_samples", 3))),
                interval_s=max(0.1, float(item.get("interval_s", 5))),
                max_wait_s=max(1.0, float(item.get("max_wait_s", 60))),
                timeout_s=max(0.2, float(item.get("timeout_s", 3))),
                expected_status=int(item.get("expected_status", 200)),
                description=str(item.get("description") or ""),
                labels={str(k): str(v) for k, v in (item.get("labels") or {}).items()},
                summary=str(item.get("summary") or ""),
                alert_description=str(item.get("alert_description") or ""),
            )
        except (TypeError, ValueError):
            continue
        probes[alertname] = probe
    return probes


def business_probe_catalog(path: str | Path | None = None) -> list[dict[str, Any]]:
    """给 /api/recovery/probes 展示的业务探针清单。"""
    out = []
    for alertname, probe in sorted(load_business_probes(path).items()):
        out.append({
            "type": "business",
            "alertname": alertname,
            "name": probe.name,
            "url": probe.url,
            "description": probe.description,
            "min_samples": probe.min_samples,
            "expect": probe.expect,
            "require_nonempty": list(probe.require_nonempty),
            "all_true": list(probe.all_true),
        })
    return out