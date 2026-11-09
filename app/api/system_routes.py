# -*- coding: utf-8 -*-
"""W6 · 有效配置回显（演示前现场核对，不返回任何密钥）。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends

from app.auth import require_access
from app.config import get_settings
from app.switches import effective_switches

router = APIRouter(prefix="/api/system", tags=["system"], dependencies=[Depends(require_access)])


@router.get("/switches")
def switches() -> dict[str, Any]:
    s = get_settings()
    return {
        "switches": effective_switches().to_dict(),
        "targets": {"prometheus": s.prometheus_url, "loki": s.loki_url},
        "event_db": s.event_db_path,
        "assets": s.assets_path,
    }
