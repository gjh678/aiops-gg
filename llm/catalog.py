"""从已配置 provider 的 OpenAI 兼容 /models 端点发现模型。

这不是“让前端随便填地址”：provider 的 base_url 和 Key 都来自服务端白名单，
前端只能选择发现结果里的 provider + model。
"""

from __future__ import annotations

import re
from typing import Any

import httpx

_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9._:/+-]{1,128}$")
_SKIP_TOKENS = ("embedding", "embed-", "rerank", "whisper", "tts-", "text-to-speech")


def _models_url(base_url: str) -> str:
    return base_url.rstrip("/") + "/models"


def _pick(item: dict[str, Any], *names: str) -> Any:
    for name in names:
        value = item.get(name)
        if value not in (None, ""):
            return value
    return None


async def discover_models(
    *,
    provider: str,
    base_url: str,
    api_key: str,
    timeout_s: float = 10.0,
) -> tuple[list[dict[str, Any]], str]:
    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        async with httpx.AsyncClient(timeout=timeout_s) as client:
            resp = await client.get(_models_url(base_url), headers=headers)
    except httpx.HTTPError as exc:
        return [], f"{type(exc).__name__}: {str(exc)[:200]}"
    if resp.status_code >= 400:
        return [], f"HTTP {resp.status_code}: {resp.text[:200]}"

    try:
        payload = resp.json()
    except ValueError:
        return [], "provider /models 返回的不是 JSON"

    raw = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(raw, list):
        return [], "provider /models 没有 data 列表"

    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id or model_id in seen or not _MODEL_ID_RE.match(model_id):
            continue
        lowered = model_id.lower()
        if any(token in lowered for token in _SKIP_TOKENS):
            continue
        seen.add(model_id)
        context = _pick(item, "context_window", "context_length", "max_context_length", "context")
        max_output = _pick(item, "max_output_tokens", "max_tokens", "max_completion_tokens")
        entry: dict[str, Any] = {
            "provider": provider,
            "model": model_id,
            "label": str(item.get("name") or model_id),
            "source": "discovered",
        }
        try:
            if context is not None:
                entry["context_window"] = int(context)
            if max_output is not None:
                entry["max_output_tokens"] = int(max_output)
        except (TypeError, ValueError):
            pass
        models.append(entry)
    models.sort(key=lambda x: str(x["model"]).lower())
    return models, ""
