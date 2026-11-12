"""Agent 调试接口：工具目录和最近调用审计。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query

from app.agent.audit import ToolAuditStore
from app.agent.registry import registry
from app.agent.skills import load_manifest
from app.auth import require_access
from app.config import get_settings
from app.identity import Identity, get_identity

router = APIRouter(prefix="/api/agent", tags=["agent"], dependencies=[Depends(require_access)])


@router.get("/tools")
def list_tools(identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    return {
        "tenant_id": identity.tenant_id,
        "tools": [
            {
                "name": spec.name,
                "description": spec.description,
                "read_only": spec.read_only,
                "timeout_s": spec.timeout_s,
            }
            for spec in registry.specs()
        ],
    }


@router.get("/skills")
def list_skills(identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    """返回 Skill / Expert manifest 及工具注册校验结果。"""
    manifest = load_manifest()
    manifest["tenant_id"] = identity.tenant_id
    return manifest


@router.get("/audit")
def list_audit(
    limit: int = Query(default=50, ge=1, le=200),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    rows = ToolAuditStore(get_settings().tool_audit_db_path).list_recent(
        identity.tenant_id, limit=limit
    )
    return {"tenant_id": identity.tenant_id, "count": len(rows), "calls": rows}
