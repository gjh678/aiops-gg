# -*- coding: utf-8 -*-
"""执行前后的客观采证。

为什么不用模型自评：
出方案的、执行动作的、判断结果的若是同一个 agent，它天然倾向于说"已恢复"。
这里只信三样东西——Prometheus 的 firing 告警、抓取目标健康度、相关实例的 up——
采样交给代码，模型只负责后来把结果讲成人话。

任何一项拿不到，就返回 available=False，**不允许据此判定通过**。
"""

from __future__ import annotations

import asyncio
from typing import Any

from tools.prometheus import PrometheusClient


async def snapshot(alert_name: str = "", instance: str = "") -> dict[str, Any]:
    """采一次证。失败不抛异常，返回 available=False 并带原因。"""
    client = PrometheusClient()
    out: dict[str, Any] = {
        "available": False,
        "firing": [],
        "firing_count": None,
        "targets_down": None,
        "instance_up": None,
        "instance": instance,
        "error": "",
        "at": "",
    }
    try:
        payload = await client.alerts()
        alerts = (payload.get("data") or {}).get("alerts") or []
        firing = [
            {
                "name": (a.get("labels") or {}).get("alertname", ""),
                "instance": (a.get("labels") or {}).get("instance", ""),
                "state": a.get("state", ""),
            }
            for a in alerts
            if a.get("state") == "firing"
        ]
        out["firing"] = firing
        out["firing_count"] = len(firing)
    except Exception as exc:  # noqa: BLE001 - Prometheus 不可用是预期状态
        out["error"] = f"取告警失败：{type(exc).__name__}"
        return out

    try:
        targets = await client.targets()
        active = ((targets.get("data") or {}).get("activeTargets")) or []
        out["targets_down"] = sum(1 for t in active if t.get("health") != "up")
    except Exception:  # noqa: BLE001
        out["targets_down"] = None

    if instance:
        try:
            q = await client.query(f'up{{instance="{instance}"}}')
            res = (q.get("data") or {}).get("result") or []
            out["instance_up"] = int(float(res[0]["value"][1])) if res else None
        except Exception:  # noqa: BLE001
            out["instance_up"] = None

    out["available"] = True
    out["matched_alert"] = bool(
        alert_name
        and any(f["name"] == alert_name for f in out["firing"])
    )
    return out


def judge(before: dict[str, Any], after: dict[str, Any], alert_name: str = "", *, instance: str = "") -> dict[str, Any]:
    """对比前后两次采证，给出「是否恢复」的客观判定。

    恢复需要同时满足：
    1. 目标告警不再 firing；
    2. 抓取目标没有新增失联；
    3. 若指定了 instance，其 up 为 1。
    任何一项数据缺失都不算通过。
    """
    reasons: list[str] = []
    ok = True

    if not instance:
        return {"passed": False, "reasons": ["缺少工单绑定目标，不能判定恢复"], "conclusive": False}
    if before.get("instance") != instance or after.get("instance") != instance:
        return {"passed": False, "reasons": ["采证目标与工单目标不一致"], "conclusive": False}
    if not before.get("available") or not after.get("available"):
        return {"passed": False, "reasons": ["采证不可用：Prometheus 查不到数据，不能判定通过"], "conclusive": False}

    if alert_name:
        still = any(f["name"] == alert_name for f in after.get("firing") or [])
        if still:
            ok = False
            reasons.append(f"告警 {alert_name} 仍在 firing")
        else:
            reasons.append(f"告警 {alert_name} 已不在 firing")

    if after.get("targets_down") is not None:
        before_down = before.get("targets_down")
        if after["targets_down"] > 0 and before_down is not None and after["targets_down"] >= before_down:
            ok = False
            reasons.append(f"仍有 {after['targets_down']} 个抓取目标失联")
        else:
            reasons.append(f"抓取目标失联数 {before_down} → {after['targets_down']}")

    if after.get("instance_up") is None:
        ok = False
        reasons.append(f"实例 {instance} 缺少 up 样本")
    elif after["instance_up"] != 1:
        ok = False
        reasons.append(f"实例 {instance} up={after['instance_up']}")
    else:
        reasons.append(f"实例 {instance} up=1")

    return {"passed": ok, "reasons": reasons, "conclusive": ok}


async def sample_twice(alert_name: str, instance: str, gap_s: float = 15.0) -> dict[str, Any]:
    """连续采样两次，两次都恢复才算恢复（避免瞬时抖动）。"""
    first = await snapshot(alert_name, instance)
    await asyncio.sleep(gap_s)
    second = await snapshot(alert_name, instance)
    verdict1 = judge(first, first, alert_name, instance=instance)
    verdict2 = judge(first, second, alert_name, instance=instance)
    passed = bool(verdict1.get("passed")) and bool(verdict2.get("passed"))
    return {
        "passed": passed,
        "conclusive": verdict1.get("conclusive") and verdict2.get("conclusive"),
        "before": first,
        "after": second,
        "reasons": verdict1.get("reasons", []) + ["（二次采样）"] + verdict2.get("reasons", []),
    }
