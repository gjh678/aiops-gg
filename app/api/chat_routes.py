"""聊天会话 API：多会话、历史消息、知识库引用。"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.auth import require_access
from app.chat_service import answer, stream_answer
from app.chat_store import ChatStore
from app.config import get_settings
from app.identity import Identity, get_identity

router = APIRouter(prefix="/api/chat", tags=["chat"], dependencies=[Depends(require_access)])
_store: ChatStore | None = None


def get_store() -> ChatStore:
    global _store
    if _store is None:
        _store = ChatStore(get_settings().chat_db_path)
    return _store


def _client_id(value: str | None, identity: Identity) -> str:
    raw = (value or "web").strip()[:80] or "web"
    # 默认租户保持旧 client_id，避免已有会话在升级后消失；
    # 非默认租户在存储层使用复合键，防止同名浏览器串数据。
    if identity.tenant_id == "default" and identity.user_id == "owner":
        return raw
    return f"{identity.tenant_id}:{identity.user_id}:{raw}"[:180]


class CreateConversation(BaseModel):
    title: str = Field(default="新会话", max_length=80)


class SendMessage(BaseModel):
    content: str = Field(min_length=1, max_length=12000)


@router.get("/conversations")
def list_conversations(
    x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    return {"conversations": get_store().list_conversations(_client_id(x_client_id, identity))}


@router.post("/conversations")
def create_conversation(
    body: CreateConversation,
    x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    return get_store().create_conversation(_client_id(x_client_id, identity), body.title)


@router.get("/conversations/{conversation_id}")
def get_conversation(
    conversation_id: str,
    x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    data = get_store().get_conversation(conversation_id, _client_id(x_client_id, identity))
    if data is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return data


@router.delete("/conversations/{conversation_id}")
def delete_conversation(
    conversation_id: str,
    x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    if not get_store().delete_conversation(conversation_id, _client_id(x_client_id, identity)):
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"ok": True}


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: str,
    body: SendMessage,
    x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    identity: Identity = Depends(get_identity),
) -> dict[str, Any]:
    store = get_store()
    client_id = _client_id(x_client_id, identity)
    conversation = store.get_conversation(conversation_id, client_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="会话不存在")

    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="消息不能为空")

    user_message = store.add_message(conversation_id, "user", content)
    history = store.list_messages(conversation_id, client_id)[:-1]
    try:
        result = await answer(
            content,
            history,
            tenant_id=identity.tenant_id,
            user_id=identity.user_id,
            role=identity.role,
        )
    except Exception as exc:  # noqa: BLE001 - API 层要返回可读错误，不把 500 抛给聊天框
        raise HTTPException(status_code=502, detail=f"助手调用失败：{type(exc).__name__}: {exc}") from exc

    assistant_message = store.add_message(
        conversation_id,
        "assistant",
        result.text,
        citations=[c.to_dict() for c in result.citations],
        tool_calls=result.tool_calls or [],
        cost_usd=result.cost_usd,
        model=result.model,
    )
    assistant_message["usage"] = result.usage
    assistant_message["cost_usd"] = result.cost_usd
    assistant_message["error"] = result.error
    assistant_message["tool_calls"] = result.tool_calls or []
    return {
        "conversation": store.get_conversation(conversation_id, client_id),
        "user_message": user_message,
        "assistant_message": assistant_message,
    }


@router.post("/conversations/{conversation_id}/messages/stream")
async def stream_message(
    conversation_id: str,
    body: SendMessage,
    x_client_id: str | None = Header(default=None, alias="X-Client-Id"),
    identity: Identity = Depends(get_identity),
) -> StreamingResponse:
    """SSE 流式回答；token 事件逐段返回，done 事件落库。"""
    store = get_store()
    client_id = _client_id(x_client_id, identity)
    conversation = store.get_conversation(conversation_id, client_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=400, detail="消息不能为空")

    user_message = store.add_message(conversation_id, "user", content)
    history = store.list_messages(conversation_id, client_id)[:-1]

    async def event_stream():
        answer_text = ""
        citations: list[dict[str, Any]] = []
        assistant_message: dict[str, Any] | None = None
        try:
            async for event in stream_answer(
                content,
                history,
                tenant_id=identity.tenant_id,
                user_id=identity.user_id,
                role=identity.role,
            ):
                if event.get("type") == "token":
                    answer_text += event.get("text", "")
                elif event.get("type") == "meta":
                    citations = event.get("citations") or []
                elif event.get("type") == "done":
                    answer_text = event.get("text") or answer_text
                    citations = event.get("citations") or citations
                    assistant_message = store.add_message(
                        conversation_id,
                        "assistant",
                        answer_text,
                        citations=citations,
                        tool_calls=event.get("tool_calls") or [],
                        cost_usd=float(event.get("cost_usd") or 0),
                        model=event.get("model") or "",
                    )
                    assistant_message["usage"] = event.get("usage") or {}
                    assistant_message["cost_usd"] = event.get("cost_usd") or 0.0
                    assistant_message["tool_calls"] = event.get("tool_calls") or []
                    event["assistant_message"] = assistant_message
                    event["conversation"] = store.get_conversation(conversation_id, client_id)
                elif event.get("type") == "error":
                    answer_text = event.get("text") or answer_text or "模型调用失败"
                    citations = event.get("citations") or citations
                    assistant_message = store.add_message(
                        conversation_id,
                        "assistant",
                        answer_text,
                        citations=citations,
                        tool_calls=event.get("tool_calls") or [],
                        cost_usd=0.0,
                        model=event.get("model") or "",
                    )
                    assistant_message["tool_calls"] = event.get("tool_calls") or []
                    event["assistant_message"] = assistant_message
                    event["conversation"] = store.get_conversation(conversation_id, client_id)
                yield "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"
        except Exception as exc:  # noqa: BLE001 - 流已经开始，只能把错误作为事件返回
            payload = {"type": "error", "text": f"流式回答失败：{type(exc).__name__}: {exc}"}
            yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
