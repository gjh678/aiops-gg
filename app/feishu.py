"""飞书自建应用机器人：接收消息、调用 AIOps 助手、回复消息。

飞书自建应用需要配置：
- App ID / App Secret
- 事件订阅回调地址：``/api/feishu/events``
- 事件：``im.message.receive_v1``
- 权限：接收消息、发送消息

群机器人 webhook 仍由 ``app.alerts.push_feishu`` 使用，专门做告警推送；
本模块负责“能收到消息并能回复”的应用机器人。
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import httpx

from app.chat_service import answer
from app.chat_store import ChatStore
from app.config import get_settings
from app.logging import get_logger

logger = get_logger(__name__)

_token_cache: dict[str, tuple[str, float]] = {}
_token_lock = threading.Lock()
_chat_store: ChatStore | None = None


class FeishuError(RuntimeError):
    pass


class FeishuStore:
    """消息去重：飞书回调会重试，不能对同一条消息重复回答。"""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _init(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS seen_messages (
                    message_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL
                )
                """
            )

    def claim(self, message_id: str) -> bool:
        """第一次见到返回 True；重复事件返回 False。"""
        if not message_id:
            return True
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT OR IGNORE INTO seen_messages(message_id, created_at) VALUES(?,?)",
                (message_id, time.strftime("%Y-%m-%dT%H:%M:%S%z")),
            )
            return cur.rowcount == 1


def _chat_store() -> ChatStore:
    global _chat_store
    if _chat_store is None:
        _chat_store = ChatStore(get_settings().chat_db_path)
    return _chat_store


def _decrypt_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """飞书开启加密回调时解出事件 JSON。"""
    encrypted = payload.get("encrypt")
    if not encrypted:
        return payload
    key_text = get_settings().feishu_encrypt_key.strip()
    if not key_text:
        raise FeishuError("收到加密事件，但未配置 FEISHU_ENCRYPT_KEY")
    try:
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives import padding
    except Exception as exc:  # pragma: no cover - 依赖缺失时给出可读错误
        raise FeishuError("服务端缺少 cryptography，无法解密飞书事件") from exc

    raw = base64.b64decode(encrypted)
    if len(raw) < 32:
        raise FeishuError("飞书加密事件长度不合法")
    iv, ciphertext = raw[:16], raw[16:]
    key = hashlib.sha256(key_text.encode("utf-8")).digest()
    decryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    unpadder = padding.PKCS7(128).unpadder()
    plain = unpadder.update(padded) + unpadder.finalize()
    return json.loads(plain.decode("utf-8"))


def _event_token(payload: dict[str, Any]) -> str:
    return str(
        payload.get("token")
        or payload.get("header", {}).get("token")
        or ""
    )


def verify_token(payload: dict[str, Any]) -> None:
    expected = get_settings().feishu_verification_token.strip()
    if expected and _event_token(payload) != expected:
        raise FeishuError("飞书 verification token 不匹配")


async def tenant_access_token() -> str:
    settings = get_settings()
    app_id = settings.feishu_app_id.strip()
    app_secret = settings.feishu_app_secret.strip()
    if not app_id or not app_secret:
        raise FeishuError("未配置 FEISHU_APP_ID / FEISHU_APP_SECRET")
    with _token_lock:
        cached = _token_cache.get(app_id)
        if cached and cached[1] > time.time() + 60:
            return cached[0]
    base = settings.feishu_api_base.rstrip("/")
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            f"{base}/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": app_id, "app_secret": app_secret},
        )
    data = r.json()
    token = str(data.get("tenant_access_token") or "")
    if not token:
        raise FeishuError(f"获取 tenant_access_token 失败：{data.get('msg') or r.status_code}")
    with _token_lock:
        _token_cache[app_id] = (token, time.time() + float(data.get("expire") or 7200))
    return token


async def send_text(chat_id: str, text: str) -> dict[str, Any]:
    settings = get_settings()
    token = await tenant_access_token()
    base = settings.feishu_api_base.rstrip("/")
    content = json.dumps({"text": text[:20000]}, ensure_ascii=False)
    async with httpx.AsyncClient(timeout=15) as client:
        r = await client.post(
            f"{base}/open-apis/im/v1/messages",
            params={"receive_id_type": "chat_id"},
            headers={"Authorization": f"Bearer {token}"},
            json={
                "receive_id": chat_id,
                "msg_type": "text",
                "content": content,
            },
        )
    data = r.json()
    if data.get("code") != 0:
        # token 过期时下一次会重新获取，不把 token 写进日志
        raise FeishuError(f"飞书发送失败：{data.get('msg') or r.status_code}")
    return {"ok": True, "message_id": (data.get("data") or {}).get("message_id", "")}


def extract_text(event: dict[str, Any]) -> str:
    message = (event.get("event") or {}).get("message") or {}
    if message.get("msg_type") != "text":
        return ""
    raw = message.get("content") or "{}"
    try:
        content = json.loads(raw) if isinstance(raw, str) else raw
        text = str((content or {}).get("text") or "")
    except (TypeError, json.JSONDecodeError):
        return ""
    # 群里 @机器人 会带 @_user_xxx，先去掉再交给助手
    text = re.sub(r"@_user_\S+", "", text).strip()
    return text


async def process_event(payload: dict[str, Any]) -> dict[str, Any]:
    """处理一条 im.message.receive_v1；异常由调用方记录，不能影响回调 200。"""
    settings = get_settings()
    event = payload.get("event") or {}
    message = event.get("message") or {}
    message_id = str(message.get("message_id") or "")
    chat_id = str(message.get("chat_id") or "")
    chat_type = str(message.get("chat_type") or "")
    sender_type = str((event.get("sender") or {}).get("sender_type") or "")
    if sender_type in {"app", "bot"}:
        return {"ok": True, "skipped": "忽略机器人消息"}
    text = extract_text(payload)
    if not message_id or not chat_id or not text:
        return {"ok": True, "skipped": "非文本消息或缺少 chat_id"}

    store = FeishuStore(settings.feishu_db_path)
    if not store.claim(message_id):
        return {"ok": True, "duplicate": True}
    if not settings.feishu_app_id or not settings.feishu_app_secret:
        logger.warning("feishu message skipped: app credentials missing")
        return {"ok": False, "reason": "未配置飞书应用凭据"}

    chat = _chat_store()
    client_id = f"feishu:{chat_id}"
    conversations = chat.list_conversations(client_id)
    if conversations:
        conversation_id = conversations[0]["id"]
    else:
        conv = chat.create_conversation(client_id, f"飞书 {chat_type or 'chat'} {chat_id[-6:]}")
        conversation_id = conv["id"]

    chat.add_message(conversation_id, "user", text)
    history = chat.list_messages(conversation_id, client_id)[:-1]
    sender = (event.get("sender") or {}).get("sender_id") or {}
    open_id = str(sender.get("open_id") or "feishu-user")
    try:
        result = await answer(
            text,
            history,
            tenant_id="default",
            user_id=f"feishu:{open_id}",
            role="viewer",
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("feishu answer failed")
        reply = f"助手暂时不可用：{type(exc).__name__}"
        try:
            await send_text(chat_id, reply)
        except Exception:
            logger.exception("feishu error reply failed")
        return {"ok": False, "reason": "answer_failed"}

    reply = (result.text or "").strip()
    if result.citations:
        refs = "\n".join(f"- {c.source}" for c in result.citations[:5])
        reply = f"{reply}\n\n参考：\n{refs}"
    chat.add_message(
        conversation_id,
        "assistant",
        reply,
        citations=[c.to_dict() for c in result.citations],
        tool_calls=result.tool_calls or [],
        cost_usd=result.cost_usd,
        model=result.model,
    )
    try:
        sent = await send_text(chat_id, reply)
        return {"ok": True, **sent}
    except Exception as exc:  # noqa: BLE001
        logger.exception("feishu reply failed")
        return {"ok": False, "reason": type(exc).__name__}


def status() -> dict[str, Any]:
    s = get_settings()
    return {
        "app_configured": bool(s.feishu_app_id and s.feishu_app_secret),
        "webhook_configured": bool(s.feishu_webhook),
        "verification_token_configured": bool(s.feishu_verification_token),
        "encrypt_key_configured": bool(s.feishu_encrypt_key),
    }
