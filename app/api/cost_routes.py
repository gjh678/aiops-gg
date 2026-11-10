"""成本查询 API。"""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends

from app.auth import require_access
from app.config import get_settings
from app.llm_runtime import get_runtime

router = APIRouter(prefix="/api/cost", tags=["cost"], dependencies=[Depends(require_access)])


@router.get("/summary")
def cost_summary(range: Literal["today", "7d", "30d", "all"] = "today") -> dict[str, Any]:
    runtime = get_runtime()
    days = {"today": 1, "7d": 7, "30d": 30, "all": 0}[range]
    if runtime.cost_store is None:
        summary = {"days": days, "calls": 0, "total_tokens": 0, "cost_usd": 0.0}
    else:
        summary = runtime.cost_store.summary(days=days)
    settings = get_settings()
    profile = runtime.current_profile()
    return {
        "range": range,
        "profile_id": profile.id,
        "provider": profile.provider,
        "model": profile.model,
        "summary": summary,
        "budget": {
            "per_run_usd": settings.budget_usd_per_run,
            "per_day_usd": settings.budget_usd_per_day,
            "today_cost_usd": runtime.cost_store.today().get("cost_usd", 0.0)
            if runtime.cost_store is not None
            else 0.0,
        },
        "note": "费用按本地价格表估算，不是厂商账单；厂商余额需单独接入。",
    }
