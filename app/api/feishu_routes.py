"""飞书事件回调入口。

飞书控制台把事件订阅地址填为：
  https://<你的域名>/api/feishu/events

该路由必须公开（飞书不会带平台 X-Access-Token），安全边界由飞书
verification token / encrypt key 和消息去重保证。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request

from app import feishu
from app.auth import require_access
from app.identity import Identity, get_identity

public_router = APIRouter(prefix="/api/feishu", tags=["feishu"])
router = APIRouter(
    prefix="/api/feishu", tags=["feishu"], dependencies=[Depends(require_access)]
)


@public_router.post("/events")
async def feishu_events(request: Request, background: BackgroundTasks) -> dict[str, Any]:
    try:
        payload = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail="事件不是合法 JSON") from exc
    try:
        payload = feishu._decrypt_payload(payload)
        feishu.verify_token(payload)
    except feishu.FeishuError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc

    # 飞书 URL 校验：必须原样返回 challenge；不要在这里启动后台任务。
    if payload.get("type") == "url_verification" or payload.get("challenge"):
        return {"challenge": payload.get("challenge", "")}

    header = payload.get("header") or {}
    if header.get("event_type") != "im.message.receive_v1":
        return {"code": 0, "ignored": header.get("event_type", "")}

    # 立刻 ACK，避免飞书等待 LLM 超过回调超时；真正处理放后台。
    background.add_task(feishu.process_event, payload)
    return {"code": 0}


@router.get("/status")
def feishu_status(identity: Identity = Depends(get_identity)) -> dict[str, Any]:
    return {"tenant_id": identity.tenant_id, **feishu.status()}
