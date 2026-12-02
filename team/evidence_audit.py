# -*- coding: utf-8 -*-
"""诊断证据审计：给每条证据补固定标签，并强制 finding 引用真实证据 id。

为什么单独一层：
- 模型常把「CPU 87%」只写进一句 summary，复盘时没法按指标聚合，也没法核对；
- 模型偶尔会写 ``support_evidence_refs: ["E9"]``，而 E9 根本不存在；
- 「高置信度误报自动关单」必须以证据存在且引用可追溯为前提，
  否则等于让模型自己给自己签字。

本模块只做确定性的结构校验：不调用模型、不访问网络、不编造观测值。
字段缺失一律如实写「未知」。
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

UNKNOWN = "未知"
EVIDENCE_CURRENT_S = 120
EVIDENCE_STALE_S = 600

# 「未发现故障」的各种写法：自动关单只认这些取值
_NONE_VALUES = {
    "none", "null", "n/a", "na", "nil", "-", "无", "无故障", "未发现故障",
    "误报", "false", "false_positive", "no_issue", "no_fault",
}

# 从 evidence.summary 里兜底抽取「数字 + 单位」。
# 只有恰好一个候选时才采用，多个数字就放弃——宁可标未知，也不猜错。
_VALUE_UNIT = re.compile(
    r"(-?\d+(?:\.\d+)?)\s*(%|ms|us|s|MB/s|MB|GB|KB|B|核|个|次|条|台|分钟|小时|天)"
)

_SOURCE_HINTS: tuple[tuple[str, str], ...] = (
    ("prometheus", "prometheus"),
    ("metric", "prometheus"),
    ("promql", "prometheus"),
    ("docker", "docker"),
    ("container", "docker"),
    ("loki", "loki"),
    ("journal", "loki"),
    ("log", "loki"),
    ("knowledge", "knowledge"),
    ("kb", "knowledge"),
    ("ssh", "host"),
    ("host", "host"),
    ("shell", "host"),
    ("file", "host"),
)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _number(value: Any) -> float | int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    text = _text(value)
    if not text:
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return int(num) if num.is_integer() else num


def _source_of(tool: str, given: Any) -> str:
    source = _text(given)
    if source:
        return source
    low = tool.lower()
    for needle, name in _SOURCE_HINTS:
        if needle in low:
            return name
    return UNKNOWN


def _metric_of(item: dict[str, Any], tool: str) -> str:
    for key in ("metric", "query", "indicator", "name"):
        val = _text(item.get(key))
        if val:
            return val
    return UNKNOWN


def _timestamp_of(item: dict[str, Any]) -> str:
    for key in ("at", "timestamp", "time", "collected_at", "observed_at"):
        val = _text(item.get(key))
        if val:
            return val
    return UNKNOWN


def _normalize_timestamp(value: str, now: datetime | None = None) -> tuple[str, bool]:
    """修正常见的「UTC 时钟 + 本地时区后缀」错误。

    模型经常把 07:40Z 写成 ``2026-11-04T07:40:21+08:00``：
    时区后缀是 +08:00，钟表却是 UTC。判定方法是把「去掉时区的钟表值」
    当作 UTC 与当前时刻比较——若吻合，说明钟表值就是 UTC，按本地时区重写。
    其它情况一律不改，宁保留原值也不猜。
    """
    if not value or value == UNKNOWN:
        return value, False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value, False

    now = now or datetime.now(timezone.utc)
    if parsed.tzinfo is not None:
        delta = abs((parsed.astimezone(timezone.utc) - now).total_seconds())
    else:
        delta = abs((parsed.replace(tzinfo=timezone.utc) - now).total_seconds())
    if delta <= 600:
        return value, False

    wall_clock_as_utc = parsed.replace(tzinfo=None).replace(tzinfo=timezone.utc)
    if abs((wall_clock_as_utc - now).total_seconds()) <= 600:
        local = wall_clock_as_utc.astimezone().isoformat(timespec="seconds")
        return local, True
    return value, False


def _freshness_of(at: str, now: datetime, *, fallback: bool = False) -> tuple[float | None, str]:
    if fallback or not at or at == UNKNOWN:
        return None, "unknown"
    try:
        parsed = datetime.fromisoformat(at.replace("Z", "+00:00"))
    except ValueError:
        return None, "unknown"
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    age = (now.astimezone(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds()
    if age < -120:
        return None, "unknown"
    age = max(0.0, age)
    freshness = "current" if age <= EVIDENCE_CURRENT_S else ("recent" if age <= EVIDENCE_STALE_S else "stale")
    return round(age, 1), freshness


def _value_unit_of(item: dict[str, Any]) -> tuple[Any, str]:
    value = item.get("value", item.get("observed", item.get("reading")))
    unit = _text(item.get("unit") or item.get("uom"))
    if value is not None and _text(value):
        return value, unit or UNKNOWN
    summary = _text(item.get("summary") or item.get("text") or item.get("observation"))
    matches = _VALUE_UNIT.findall(summary)
    if len(matches) == 1:
        raw, parsed_unit = matches[0]
        return _number(raw) if _number(raw) is not None else raw, unit or parsed_unit
    return None, unit or UNKNOWN


def normalize_evidence(
    items: Any, *, observed_at: str | None = None, now: datetime | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """把模型给的 evidence 统一成固定标签结构，返回 (证据列表, 问题列表)。"""
    issues: list[str] = []
    if not isinstance(items, list):
        return [], ["evidence 不是数组"]

    out: list[dict[str, Any]] = []
    used: set[str] = set()
    next_id = 1
    for raw in items:
        if isinstance(raw, str):
            raw = {"summary": raw}
        if not isinstance(raw, dict):
            issues.append("evidence 中存在非对象条目，已跳过")
            continue

        item = dict(raw)
        eid = _text(item.get("id") or item.get("eid"))
        if not eid or eid in used:
            while f"E{next_id}" in used:
                next_id += 1
            eid = f"E{next_id}"
            next_id += 1
            if _text(item.get("id")):
                issues.append(f"证据 id 重复或非法：{_text(item.get('id'))}，已重编为 {eid}")
        used.add(eid)

        tool = _text(item.get("tool") or item.get("source_tool") or item.get("action"))
        value, unit = _value_unit_of(item)
        at_raw = _timestamp_of(item)
        at, at_adjusted = _normalize_timestamp(at_raw, now)
        if (not at or at == UNKNOWN) and observed_at:
            at = observed_at
            at_raw = observed_at
            at_adjusted = False
        ev = {
            "id": eid,
            "by_role": _text(item.get("by_role") or "诊断岗"),
            "at": at,
            "source": _source_of(tool, item.get("source")),
            "tool": tool or UNKNOWN,
            "metric": _metric_of(item, tool),
            "value": value if value is not None else UNKNOWN,
            "unit": unit,
            "command": item.get("command"),
            "summary": _text(item.get("summary") or item.get("text") or item.get("observation")),
            "raw_ref": _text(item.get("raw_ref") or item.get("ref") or item.get("raw") or item.get("url")),
            "sha256": item.get("sha256"),
        }
        if (not _text(raw.get("at")) and observed_at):
            ev["at_source"] = "audit_fallback"
        if at_adjusted:
            ev["at_raw"] = at_raw
            ev["timestamp_adjusted"] = True
        ev["observed_at"] = ev["at"]
        age_s, freshness = _freshness_of(
            ev["at"], now or datetime.now(timezone.utc),
            fallback=ev.get("at_source") == "audit_fallback",
        )
        ev["age_s"] = age_s
        ev["freshness"] = freshness
        ev["complete"] = all(
            ev[key] not in ("", None, UNKNOWN) for key in ("metric", "value", "unit", "source", "at")
        )
        out.append(ev)

    return out, issues


def _refs_of(finding: dict[str, Any]) -> list[str]:
    refs = finding.get("support_evidence_refs")
    if refs is None:
        refs = finding.get("evidence_refs")
    if refs is None:
        refs = finding.get("refs")
    if isinstance(refs, str):
        refs = [refs]
    if not isinstance(refs, list):
        return []
    return [ref for ref in (_text(x) for x in refs) if ref]


def normalize_findings(
    findings: Any, valid_ids: set[str]
) -> tuple[list[dict[str, Any]], list[str], list[str], int]:
    """校验 finding → evidence 的引用。

    返回 (保留的 findings, 被移到 unverified 的说明, 悬空引用, 原始 finding 数)。
    """
    if not isinstance(findings, list):
        return [], [], [], 0

    kept: list[dict[str, Any]] = []
    moved: list[str] = []
    dangling: list[str] = []
    next_id = 1
    for raw in findings:
        if isinstance(raw, str):
            raw = {"claim": raw}
        if not isinstance(raw, dict):
            continue
        claim = _text(raw.get("claim") or raw.get("text") or raw.get("summary"))
        if not claim:
            continue
        refs = _refs_of(raw)
        bad = [ref for ref in refs if ref not in valid_ids]
        dangling.extend(bad)
        good = [ref for ref in refs if ref in valid_ids]
        if not good:
            moved.append(f"（缺证据引用）{claim}")
            continue
        fid = _text(raw.get("id"))
        if not fid:
            fid = f"F{next_id}"
            next_id += 1
        kept.append({
            "id": fid,
            "claim": claim,
            "support_evidence_refs": good,
            "confidence": _number(raw.get("confidence")),
        })
    return kept, moved, dangling, len(findings)


def audit_diagnosis(
    payload: dict[str, Any], *, observed_at: str | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """返回补齐标签、校验引用后的诊断 payload（不修改入参）。

    新增字段：
    - ``evidence_quality``：证据总数、五标签完整数、完整率、引用问题；
    - ``evidence_version``：结构版本，便于答辩时说明口径。
    """
    out = dict(payload or {})
    evidence, issues = normalize_evidence(out.get("evidence"), observed_at=observed_at, now=now)
    valid_ids = {item["id"] for item in evidence}
    findings, moved, dangling, findings_total = normalize_findings(out.get("findings"), valid_ids)

    unverified = out.get("unverified")
    if not isinstance(unverified, list):
        unverified = []
    unverified = [_text(x) for x in unverified if _text(x)] + moved

    complete = sum(1 for item in evidence if item.get("complete"))
    quality = {
        "version": "evidence-v1",
        "total": len(evidence),
        "complete": complete,
        "complete_ratio": round(complete / len(evidence), 3) if evidence else 0.0,
        "freshness": {
            name: sum(1 for item in evidence if item.get("freshness") == name)
            for name in ("current", "recent", "stale", "unknown")
        },
        "findings_total": findings_total,
        "findings_kept": len(findings),
        "dangling_refs": sorted(set(dangling)),
        "issues": issues,
    }
    if not evidence:
        quality["issues"] = issues + ["证据清单为空"]
    if findings_total != len(findings):
        quality["issues"] = quality["issues"] + [
            f"{findings_total - len(findings)} 条 finding 缺少有效证据引用，已移入 unverified"
        ]

    out["evidence"] = evidence
    out["findings"] = findings
    out["unverified"] = unverified
    out["evidence_quality"] = quality
    out["evidence_version"] = "evidence-v1"
    if not findings and not any(item.get("complete") for item in evidence):
        cause = _text(out.get("root_cause"))
        if cause and cause.lower() not in _NONE_VALUES and cause.lower() not in {"unknown", "未知"}:
            out.setdefault("root_cause_hypothesis", cause)
            out.setdefault("open_questions", [f"核对根因假设：{cause}"])
            out["root_cause"] = "unknown"
    return out


def diagnosis_contract_issues(
    payload: dict[str, Any],
    *,
    affected_services: list[str] | tuple[str, ...] = (),
) -> list[str]:
    """返回诊断 JSON 不满足比赛契约的原因；空列表表示可接受。

    这里只做结构判断，不替模型补根因。真正修复由诊断岗再做一次
    「无工具、只输出 JSON」的修正调用，避免把推断直接伪装成证据。
    """
    audited = audit_diagnosis(dict(payload or {}))
    quality = audited.get("evidence_quality") or {}
    issues: list[str] = []

    root = _text(audited.get("root_cause"))
    root_low = root.lower()
    if not root:
        issues.append("root_cause 不能为空")
    if root_low in {"unknown", "未知"} and not _text(audited.get("root_cause_hypothesis")):
        issues.append("根因未成立时必须写 root_cause_hypothesis")
    if root_low and root_low not in _NONE_VALUES and root_low not in {"unknown", "未知"}:
        if not audited.get("findings"):
            issues.append("有根因结论但没有带有效证据引用的 finding")

    total = int(quality.get("total") or 0)
    complete = int(quality.get("complete") or 0)
    if total <= 0:
        issues.append("evidence 不能为空")
    elif complete <= 0:
        issues.append("没有一条证据同时具备 metric/value/unit/source/at 五标签")

    excluded = audited.get("excluded_candidates")
    if not isinstance(excluded, list):
        issues.append("excluded_candidates 必须是数组")
    else:
        for index, item in enumerate(excluded, start=1):
            if not isinstance(item, dict):
                issues.append(f"excluded_candidates[{index}] 必须是对象")
                continue
            if not _text(item.get("candidate")):
                issues.append(f"excluded_candidates[{index}] 缺少 candidate")
            if not _text(item.get("reason")):
                issues.append(f"excluded_candidates[{index}] 缺少 reason")
            refs = item.get("evidence_refs")
            if not isinstance(refs, list) or not [r for r in (_text(x) for x in refs) if r]:
                issues.append(f"excluded_candidates[{index}] 缺少 evidence_refs")

    if len(list(affected_services)) > 1 and not excluded:
        issues.append("存在多个受影响服务，excluded_candidates 不能为空")

    return issues


def false_positive_verdict(
    diagnosis: dict[str, Any] | None,
    remediation: dict[str, Any] | None,
    min_confidence: float = 0.9,
) -> dict[str, Any]:
    """判断一张工单是否满足「高置信度误报自动关单」。

    条件（全部满足）：
    1. ``root_cause`` 是 none / 无故障 / 误报 等取值；
    2. ``confidence`` >= min_confidence；
    3. 处置方案 ``steps`` 为空；
    4. 至少有一条证据，且所有 finding 的引用都能落到真实证据 id。

    返回结构化判定，页面直接展示 reasons。
    """
    dg = diagnosis or {}
    rm = remediation or {}
    root = _text(dg.get("root_cause")).lower()
    confidence = _number(dg.get("confidence"))
    steps = rm.get("steps")
    steps = steps if isinstance(steps, list) else []
    quality = dg.get("evidence_quality") if isinstance(dg.get("evidence_quality"), dict) else {}

    reasons: list[str] = []
    if root not in _NONE_VALUES:
        reasons.append(f"根因不是误报：{root or '未知'}")
    if confidence is None or confidence < min_confidence:
        reasons.append(f"置信度不足：{confidence if confidence is not None else '未知'} < {min_confidence}")
    if steps:
        reasons.append(f"仍有 {len(steps)} 个处置步骤，不能按误报关单")
    if int(quality.get("total") or 0) < 1:
        reasons.append("没有证据，不能自动关单")
    if int(quality.get("complete") or 0) < 1:
        reasons.append("没有一条证据同时具备 metric/value/unit/source/at 五标签")
    if quality.get("dangling_refs"):
        reasons.append(f"存在悬空证据引用：{', '.join(quality['dangling_refs'])}")
    if int(quality.get("findings_total") or 0) != int(quality.get("findings_kept") or 0):
        reasons.append("存在缺少有效证据引用的 finding")

    return {
        "eligible": not reasons,
        "reasons": reasons,
        "root_cause": root,
        "confidence": confidence,
        "steps": len(steps),
        "evidence_total": int(quality.get("total") or 0),
    }
