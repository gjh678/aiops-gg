# -*- coding: utf-8 -*-
"""恢复验证：验症状，不验告警状态。

## 为什么要这个模块

演练里 3 张工单卡在「已批准」，不是诊断错了，是验证器错了：

    evidence.sample_twice 隔 15 秒采两次 → 而 rate(...[2m]) 要 2 分钟才滑过去

告警状态是**滞后指标**：它必须等整个表达式窗口滑过去才变 resolved。
故障是否恢复是**即时指标**：现在的 CPU、现在的磁盘、现在的 up。

把「等告警变 resolved」当成「验证故障恢复」，等价于用监控系统的状态机
去推断业务事实。规则窗口一改，验证器就悄悄失效——而且不会报错。

## 本模块的做法

1. 每个告警配一个 **probe**：直接查症状表达式 + 期望区间；
2. 连续 N 次（默认 2 次）落在期望区间才算恢复，避免单点抖动；
3. 没有 probe 的告警，才回退到「等 alert 变 resolved」，
   超时预算**从规则自身算**（range + for + 评估周期），不写死 180 秒。

这样 `increase(...[10m])` 这类规则也不会误判——因为它根本不需要等窗口。

## 用法

    checker = RecoveryChecker(PrometheusClient())
    result = await checker.wait_recovered("CpuUsageHigh")
    if result.passed:
        ...

阈值可用环境变量覆盖，避免把某台机器的经验值写死在代码里：

    AIOPS_PROBE_OVERRIDES='{"CpuUsageHigh":{"threshold":70},"LoadAverageHigh":{"threshold":6}}'
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from app import business_probe as business_probes_module
from app.config import get_settings

# --------------------------------------------------------------------------
# 探针定义
# --------------------------------------------------------------------------

Direction = Literal["below", "at_least", "above"]


@dataclass(frozen=True)
class Probe:
    """一条告警的恢复判据。

    注意：promql 是**症状**表达式，不是告警规则的复制。
    症状判定不依赖规则窗口，所以不受 rate/increase 的时间范围影响。
    """

    alertname: str
    promql: str
    threshold: float
    direction: Direction = "below"
    reduce: Literal["max", "min", "avg"] = "max"
    min_samples: int = 2
    description: str = ""
    unit: str = ""


# 演练里出现过的 10 条低危 + 10 条高危。阈值只是保守默认值，
# 真实环境请用 AIOPS_PROBE_OVERRIDES 覆盖。
PROBES: dict[str, Probe] = {
    p.alertname: p
    for p in (
        # ---- 低危 ----
        Probe(
            "CpuUsageHigh",
            '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[1m])) * 100)',
            80, "below", "max",
            description="CPU 非空闲占比回落到 80% 以下",
            unit="%",
        ),
        Probe(
            "MemoryUsageHigh",
            "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
            90, "below", "max",
            description="可用内存恢复到 10% 以上",
            unit="%",
        ),
        Probe(
            "DiskUsageHigh",
            '100 - 100 * node_filesystem_avail_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}'
            ' / node_filesystem_size_bytes{mountpoint="/",fstype!~"tmpfs|overlay"}',
            85, "below", "max",
            description="根分区使用率回落到 85% 以下",
            unit="%",
        ),
        Probe(
            "LoadAverageHigh",
            "node_load5",
            4, "below", "max",
            description="5 分钟负载回落到阈值以下（默认 4，按核数覆盖）",
        ),
        Probe(
            "SwapUsageHigh",
            "100 * (node_memory_SwapTotal_bytes - node_memory_SwapFree_bytes)"
            " / clamp_min(node_memory_SwapTotal_bytes, 1)",
            50, "below", "max",
            description="swap 使用率回落到 50% 以下",
            unit="%",
        ),
        Probe(
            "IowaitHigh",
            'avg(rate(node_cpu_seconds_total{mode="iowait"}[1m])) * 100',
            10, "below", "max",
            description="iowait 占比回落到 10% 以下",
            unit="%",
        ),
        Probe(
            "ContextSwitchHigh",
            "rate(node_context_switches_total[1m])",
            200000, "below", "max",
            description="每秒上下文切换回落到阈值以下",
            unit="/s",
        ),
        Probe(
            "DiskUtilizationHigh",
            "max(rate(node_disk_io_time_seconds_total[1m])) * 100",
            80, "below", "max",
            description="磁盘繁忙度回落到 80% 以下",
            unit="%",
        ),
        Probe(
            "ScrapeTargetSlow",
            "max(scrape_duration_seconds)",
            1.0, "below", "max",
            description="抓取耗时回落到 1 秒以内",
            unit="s",
        ),
        Probe(
            "OOMKillDetected",
            "increase(node_vmstat_oom_kill[1m])",
            1, "below", "max",
            description="最近 1 分钟不再发生 OOM kill",
            unit="次",
        ),
        # ---- 高危 ----
        Probe(
            "InstanceDown",
            "min(up)",
            1, "at_least", "min",
            description="所有抓取目标恢复 up",
        ),
        Probe(
            "NodeExporterDown",
            'min(up{job=~".*node.*"})',
            1, "at_least", "min",
            description="node-exporter 恢复 up",
        ),
        Probe(
            "ScrapeTargetTimeout",
            "max(scrape_duration_seconds)",
            5.0, "below", "max",
            description="抓取耗时回落到超时线以内",
            unit="s",
        ),
        Probe(
            "DiskUsageCritical",
            '100 - 100 * node_filesystem_avail_bytes{mountpoint="/"}'
            ' / node_filesystem_size_bytes{mountpoint="/"}',
            95, "below", "max",
            description="根分区使用率回落到 95% 以下",
            unit="%",
        ),
        Probe(
            "CpuSaturationCritical",
            '100 - (avg(rate(node_cpu_seconds_total{mode="idle"}[1m])) * 100)',
            95, "below", "max",
            description="CPU 非空闲占比回落到 95% 以下",
            unit="%",
        ),
        Probe(
            "MemoryPressureCritical",
            "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
            95, "below", "max",
            description="内存使用率回落到 95% 以下",
            unit="%",
        ),
        Probe(
            "LoadAverageCritical",
            "node_load5",
            8, "below", "max",
            description="5 分钟负载回落到阈值以下",
        ),
        Probe(
            "SwapExhaustion",
            "100 * (node_memory_SwapTotal_bytes - node_memory_SwapFree_bytes)"
            " / clamp_min(node_memory_SwapTotal_bytes, 1)",
            80, "below", "max",
            description="swap 使用率回落到 80% 以下",
            unit="%",
        ),
        Probe(
            "FilesystemReadOnly",
            "max(node_filesystem_readonly)",
            1, "below", "max",
            description="文件系统不再是只读挂载",
        ),
        Probe(
            "PrometheusConfigReloadFailed",
            "max(prometheus_config_last_reload_successful)",
            1, "at_least", "min",
            description="Prometheus 配置热重载恢复成功",
        ),
    )
}


def load_overrides(raw: str | None = None) -> dict[str, Probe]:
    """从环境变量覆盖阈值，避免把某台机器的经验值写死。"""
    raw = raw if raw is not None else os.environ.get("AIOPS_PROBE_OVERRIDES", "")
    if not raw.strip():
        return dict(PROBES)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return dict(PROBES)

    merged = dict(PROBES)
    for alertname, patch in (data or {}).items():
        base = merged.get(alertname)
        if base is None or not isinstance(patch, dict):
            continue
        merged[alertname] = Probe(
            alertname=base.alertname,
            promql=patch.get("promql", base.promql),
            threshold=float(patch.get("threshold", base.threshold)),
            direction=patch.get("direction", base.direction),
            reduce=patch.get("reduce", base.reduce),
            min_samples=int(patch.get("min_samples", base.min_samples)),
            description=base.description,
            unit=base.unit,
        )
    return merged


# --------------------------------------------------------------------------
# PromQL 窗口解析：回退路径的超时预算要从规则自身算
# --------------------------------------------------------------------------

_RANGE_RE = re.compile(r"\[(\d+)([smhdwy])\]")
_UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800, "y": 31536000}


_RULE_CMP_RE = re.compile(r"(?P<op>>=|<=|>|<)\s*(?P<value>-?\d+(?:\.\d+)?)\s*$")


def parse_rule_threshold(expr: str) -> tuple[Direction, float] | None:
    """从告警表达式里读出阈值，并给出“恢复”应该用的反向条件。

    `... > 5`  → 恢复条件是 `< 5`  → ("below", 5)
    `... >= 10` → 恢复条件是 `< 10` → ("below", 10)
    `... < 1`  → 恢复条件是 `>= 1` → ("at_least", 1)
    `... > 0`  → 事件计数型，恢复条件是 `< 1` → ("below", 1)

    解析不出来就返回 None，调用方回退到探针表里的默认阈值。
    这是为了避免「规则写 >5%，探针却按 50% 判恢复」这种假通过。
    """
    match = _RULE_CMP_RE.search((expr or "").strip())
    if match is None:
        return None
    op = match.group("op")
    value = float(match.group("value"))
    direction: Direction = "below" if op in {">", ">="} else "at_least"
    if direction == "below" and value == 0:
        # `increase(node_vmstat_oom_kill[10m]) > 0` 这类事件计数规则：
        # 恢复条件是「窗口内没有新事件」，即计数回到 0（< 1）。
        # 若直接返回 `< 0`，任何非负计数都不可能满足，工单会永久卡住。
        value = 1.0
    return direction, value


def parse_max_range_seconds(expr: str) -> float:
    """取表达式中最大的范围选择器（[2m] / [10m] / [1h]）。

    没有范围选择器（如 `up`、`node_load5`）时返回 0。
    """
    longest = 0.0
    for num, unit in _RANGE_RE.findall(expr or ""):
        longest = max(longest, float(num) * _UNIT_S[unit])
    return longest


def recovery_budget_seconds(expr: str, for_seconds: float, eval_interval_s: float = 30.0) -> float:
    """告警从「指标恢复」到「状态变 resolved」的最坏滞后。

    指标恢复 → 表达式窗口滑过去（range）→ for 持续时间归零（for）
             → 下一次评估（eval_interval）→ 状态翻转
    再留 20% 余量。
    """
    base = parse_max_range_seconds(expr) + max(0.0, for_seconds) + max(1.0, eval_interval_s)
    return round(base * 1.2, 1)


# --------------------------------------------------------------------------
# 结果与检查器
# --------------------------------------------------------------------------


@dataclass
class RecoveryResult:
    passed: bool
    alertname: str
    mode: str                       # probe | alert_state | unknown
    reason: str
    probe: str = ""
    observed: float | None = None
    threshold: float | None = None
    unit: str = ""
    attempts: int = 0
    elapsed_s: float = 0.0
    samples: list[float | None] = field(default_factory=list)
    business: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out = {
            "passed": self.passed,
            "alertname": self.alertname,
            "mode": self.mode,
            "reason": self.reason,
            "probe": self.probe,
            "observed": self.observed,
            "threshold": self.threshold,
            "unit": self.unit,
            "attempts": self.attempts,
            "elapsed_s": round(self.elapsed_s, 2),
            "samples": self.samples,
        }
        if self.business is not None:
            out["business"] = self.business
        return out


def _numeric_samples(payload: dict[str, Any]) -> list[float]:
    """从 Prometheus instant query 结果里取出所有数值。"""
    out: list[float] = []
    for item in (payload.get("data") or {}).get("result") or []:
        value = item.get("value")
        if not value or len(value) < 2:
            continue
        try:
            out.append(float(value[1]))
        except (TypeError, ValueError):
            continue
    return out


def _reduce(values: list[float], how: str) -> float | None:
    if not values:
        return None
    if how == "min":
        return min(values)
    if how == "avg":
        return sum(values) / len(values)
    return max(values)


def _is_recovered(value: float | None, probe: Probe) -> bool:
    if value is None:
        return False
    if probe.direction == "below":
        return value < probe.threshold
    if probe.direction == "at_least":
        return value >= probe.threshold
    return value > probe.threshold


def _criterion(probe: Probe) -> str:
    """恢复判据的短文本，避免把整条 PromQL 塞进提示里。"""
    symbol = {"below": "<", "at_least": ">=", "above": ">"}[probe.direction]
    return f"{symbol} {probe.threshold:g}{probe.unit}"


class RecoveryChecker:
    """恢复检查器。不依赖 alert.status，症状优先。"""

    def __init__(
        self,
        client: Any,
        *,
        interval_s: float = 10.0,
        max_wait_s: float = 120.0,
        probes: dict[str, Probe] | None = None,
        business_probes: dict[str, business_probes_module.BusinessProbe] | None = None,
        business_fetch: Any | None = None,
    ) -> None:
        self.client = client
        self.interval_s = interval_s
        self.max_wait_s = max_wait_s
        self.probes = probes if probes is not None else load_overrides()
        self.business_probes = (
            business_probes
            if business_probes is not None
            else business_probes_module.load_business_probes(
                get_settings().business_probes_path
            )
        )
        # 测试可注入同步 fetch；默认在调用时取模块属性，方便 monkeypatch
        self.business_fetch = business_fetch
        # 从规则解析出来的阈值缓存：同一个告警只查一次 /api/v1/rules
        self._resolved: dict[str, Probe] = {}

    # ---- 单次采样 ----

    async def sample(self, alertname: str) -> float | None:
        probe = await self._resolved_probe(alertname)
        if probe is None:
            return None
        payload = await self.client.query(probe.promql)
        return _reduce(_numeric_samples(payload), probe.reduce)

    async def _resolved_probe(self, alertname: str) -> Probe | None:
        """优先用告警规则里的阈值，取不到才用探针表默认值。"""
        if alertname in self._resolved:
            return self._resolved[alertname]
        base = self.probes.get(alertname)
        if base is None:
            return None

        resolved = base
        rule = await self._find_rule(alertname)
        if rule is not None:
            parsed = parse_rule_threshold(rule.get("query", ""))
            if parsed is not None:
                direction, threshold = parsed
                resolved = replace(base, direction=direction, threshold=threshold)
        self._resolved[alertname] = resolved
        return resolved

    # ---- 主入口 ----

    async def wait_recovered(
        self,
        alertname: str,
        *,
        max_wait_s: float | None = None,
        interval_s: float | None = None,
    ) -> RecoveryResult:
        """业务探针优先 → PromQL 症状探针 → 告警状态兜底。"""
        business = self.business_probes.get(alertname)
        if business is not None:
            return await self._business_loop(business, max_wait_s, interval_s)

        probe = await self._resolved_probe(alertname)
        if probe is not None:
            return await self._probe_loop(alertname, probe, max_wait_s, interval_s)
        return await self._alert_state_loop(alertname, max_wait_s, interval_s)

    async def _business_loop(
        self,
        probe: business_probes_module.BusinessProbe,
        max_wait_s: float | None,
        interval_s: float | None,
    ) -> RecoveryResult:
        """连续 N 次业务断言通过才算恢复；HTTP 200 但业务失败不计入。"""
        budget = probe.max_wait_s if max_wait_s is None else max_wait_s
        step = probe.interval_s if interval_s is None else interval_s
        fetch = self.business_fetch or business_probes_module.run_sample
        started = time.monotonic()
        deadline = started + budget
        samples: list[float | None] = []
        details: list[dict[str, Any]] = []
        good = 0
        attempts = 0
        last_reason = ""

        while True:
            attempts += 1
            try:
                sample = await asyncio.to_thread(fetch, probe)
            except Exception as exc:  # 探针自身失败不能当成恢复
                sample = business_probes_module.BusinessSample(
                    ok=False,
                    reason=f"业务探针执行失败：{type(exc).__name__}: {exc}",
                )
            last_reason = "" if sample.ok else sample.reason
            samples.append(1.0 if sample.ok else 0.0)
            details.append(sample.to_dict())

            good = good + 1 if sample.ok else 0
            if good >= probe.min_samples:
                return RecoveryResult(
                    passed=True,
                    alertname=probe.alertname,
                    mode="business_probe",
                    reason=(
                        f"业务探针连续 {good} 次通过"
                        f"（{probe.name or probe.url}，{sample.reason}）"
                    ),
                    probe=probe.url,
                    observed=1.0,
                    threshold=1.0,
                    unit="业务通过",
                    attempts=attempts,
                    elapsed_s=time.monotonic() - started,
                    samples=samples,
                    business={
                        "url": probe.url,
                        "consecutive_required": probe.min_samples,
                        "samples": details[-10:],
                    },
                )

            if time.monotonic() + step > deadline:
                break
            await asyncio.sleep(step)

        base = (
            f"等待 {budget:.0f}s 业务仍未恢复"
            f"（需连续 {probe.min_samples} 次通过，当前连续 {good} 次）"
        )
        return RecoveryResult(
            passed=False,
            alertname=probe.alertname,
            mode="business_probe",
            reason=f"{base}：{last_reason}" if last_reason else base,
            probe=probe.url,
            observed=samples[-1] if samples else None,
            threshold=1.0,
            unit="业务通过",
            attempts=attempts,
            elapsed_s=time.monotonic() - started,
            samples=samples,
            business={
                "url": probe.url,
                "consecutive_required": probe.min_samples,
                "samples": details[-10:],
            },
        )

    async def _probe_loop(
        self,
        alertname: str,
        probe: Probe,
        max_wait_s: float | None,
        interval_s: float | None,
    ) -> RecoveryResult:
        budget = self.max_wait_s if max_wait_s is None else max_wait_s
        step = self.interval_s if interval_s is None else interval_s
        started = time.monotonic()
        deadline = started + budget
        samples: list[float | None] = []
        good = 0
        attempts = 0

        while True:
            attempts += 1
            try:
                value = await self.sample(alertname)
            except Exception as exc:  # 探针本身失败不能当成已恢复
                value = None
                reason = f"探针查询失败：{type(exc).__name__}: {exc}"
            else:
                reason = ""
            samples.append(value)

            if _is_recovered(value, probe):
                good += 1
            else:
                good = 0

            if good >= probe.min_samples:
                return RecoveryResult(
                    passed=True,
                    alertname=alertname,
                    mode="probe",
                    reason=f"连续 {good} 次满足恢复条件（{_criterion(probe)}）",
                    probe=probe.promql,
                    observed=value,
                    threshold=probe.threshold,
                    unit=probe.unit,
                    attempts=attempts,
                    elapsed_s=time.monotonic() - started,
                    samples=samples,
                )

            if time.monotonic() + step > deadline:
                break
            await asyncio.sleep(step)

        return RecoveryResult(
            passed=False,
            alertname=alertname,
            mode="probe",
            reason=reason or f"等待 {budget:.0f}s 仍未满足恢复条件（{_criterion(probe)}）",
            probe=probe.promql,
            observed=samples[-1] if samples else None,
            threshold=probe.threshold,
            unit=probe.unit,
            attempts=attempts,
            elapsed_s=time.monotonic() - started,
            samples=samples,
        )

    async def _alert_state_loop(
        self,
        alertname: str,
        max_wait_s: float | None,
        interval_s: float | None,
    ) -> RecoveryResult:
        """没有探针时的兜底：等 alert 不再 firing。

        超时预算从规则自身算（range + for + 评估周期），不写死。
        """
        rule = await self._find_rule(alertname)
        if rule is None:
            return RecoveryResult(
                passed=False,
                alertname=alertname,
                mode="unknown",
                reason="既没有症状探针，也没有在同名告警规则里找到它：拒绝自动判定恢复",
                elapsed_s=0.0,
            )

        budget = max_wait_s
        if budget is None:
            budget = recovery_budget_seconds(
                rule.get("query", ""), float(rule.get("duration", 0) or 0)
            )
        step = self.interval_s if interval_s is None else interval_s
        started = time.monotonic()
        deadline = started + budget
        attempts = 0

        while True:
            attempts += 1
            try:
                payload = await self.client.alerts()
                still_firing = any(
                    a.get("labels", {}).get("alertname") == alertname
                    and a.get("state") == "firing"
                    for a in (payload.get("data") or {}).get("alerts") or []
                )
            except Exception:
                still_firing = True

            if not still_firing:
                return RecoveryResult(
                    passed=True,
                    alertname=alertname,
                    mode="alert_state",
                    reason=f"告警已 resolved（预算 {budget:.0f}s，来自 range+for）",
                    attempts=attempts,
                    elapsed_s=time.monotonic() - started,
                )

            if time.monotonic() + step > deadline:
                break
            await asyncio.sleep(step)

        return RecoveryResult(
            passed=False,
            alertname=alertname,
            mode="alert_state",
            reason=f"等待 {budget:.0f}s 后告警仍在 firing（预算按 range+for 计算）",
            attempts=attempts,
            elapsed_s=time.monotonic() - started,
        )

    async def _find_rule(self, alertname: str) -> dict[str, Any] | None:
        try:
            payload = await self.client.rules()
        except Exception:
            return None
        for group in (payload.get("data") or {}).get("groups") or []:
            for rule in group.get("rules") or []:
                if rule.get("name") == alertname and rule.get("type") == "alerting":
                    return rule
        return None


def probe_catalog() -> list[dict[str, Any]]:
    """给接口/前端展示：哪些告警有症状探针。"""
    out = []
    for name, p in sorted(load_overrides().items()):
        out.append({
            "alertname": name,
            "description": p.description,
            "promql": p.promql,
            "threshold": p.threshold,
            "direction": p.direction,
            "reduce": p.reduce,
            "unit": p.unit,
            "min_samples": p.min_samples,
        })
    return out
