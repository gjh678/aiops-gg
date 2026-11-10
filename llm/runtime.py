"""进程内模型运行时：当前 profile、热切换、切换前探测。

设计取舍：
- 一个进程同一时刻只有一个“新请求默认 profile”，避免同一张工单混用模型；
- 已经在跑的 Agent 持有旧 client，不会在中途被换掉；
- Key 只从服务端环境变量读取，切换接口只接收 profile_id，不接收 Key。
"""

from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from llm.base import LLMError, LLMNotConfigured, Message
from llm.cost import CostLedger
from llm.errors import classify_llm_error
from llm.openai_compat import OpenAICompatibleClient
from llm.profiles import LLMProfile, profile_map


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _json_from_text(text: str) -> dict | None:
    value = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", value, flags=re.S)
    if fenced:
        value = fenced.group(1).strip()
    try:
        data = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return None
    return data if isinstance(data, dict) else None


class LLMRuntime:
    def __init__(
        self,
        settings: Any,
        *,
        cost_store: Any = None,
        state_path: str | Path | None = None,
    ) -> None:
        self.settings = settings
        self.cost_store = cost_store
        self.profiles: dict[str, LLMProfile] = profile_map()
        self.state_path = Path(state_path) if state_path else None
        self._lock = threading.RLock()
        self._current_id = self._load_state() or self._default_profile_id()
        self._last_probe: dict[str, Any] | None = None
        self._last_error: dict[str, Any] | None = None

    # ---------- 当前 profile ----------

    def _default_profile_id(self) -> str:
        provider = str(getattr(self.settings, "llm_provider", "") or "")
        model = str(getattr(self.settings, "llm_model", "") or "")
        for profile in self.profiles.values():
            if profile.provider == provider and profile.model == model:
                return profile.id
        for profile in self.profiles.values():
            if profile.provider == provider:
                return profile.id
        return "qwen-plus"

    def _load_state(self) -> str:
        if self.state_path is None or not self.state_path.exists():
            return ""
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            profile_id = str(data.get("profile_id") or "")
        except (OSError, json.JSONDecodeError, TypeError):
            return ""
        return profile_id if profile_id in self.profiles else ""

    def _save_state(self, profile_id: str) -> None:
        if self.state_path is None:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(
                {"profile_id": profile_id, "updated_at": _now()},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.state_path)

    def current_profile(self) -> LLMProfile:
        with self._lock:
            return self.profiles[self._current_id]

    def get_profile(self, profile_id: str) -> LLMProfile:
        profile = self.profiles.get(profile_id)
        if profile is None:
            raise ValueError(f"未知模型档位：{profile_id}")
        return profile

    def _key_for(self, profile: LLMProfile) -> str:
        if not profile.api_key_required:
            return "local"
        names = [profile.api_key_env, profile.api_key_fallback]
        for name in names:
            if not name:
                continue
            value = os.getenv(name, "").strip()
            if value:
                return value
        return ""

    def key_configured(self, profile: LLMProfile | None = None) -> bool:
        profile = profile or self.current_profile()
        return bool(self._key_for(profile))

    def public_profiles(self) -> list[dict[str, Any]]:
        current = self.current_profile().id
        return [
            {
                **profile.to_public_dict(key_configured=self.key_configured(profile)),
                "current": profile.id == current,
            }
            for profile in self.profiles.values()
        ]

    def status(self) -> dict[str, Any]:
        profile = self.current_profile()
        usage = (
            self.cost_store.summary(days=1)
            if self.cost_store is not None
            else {
                "days": 1,
                "calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
                "by_model": {},
                "by_profile": {},
                "by_role": {},
                "by_day": {},
                "source": "local_price_table",
            }
        )
        return {
            "profile_id": profile.id,
            "label": profile.label,
            "provider": profile.provider,
            "model": profile.model,
            "base_url": profile.base_url,
            "configured": self.key_configured(profile),
            "key_configured": self.key_configured(profile),
            "supports_json": profile.supports_json,
            "supports_tools": profile.supports_tools,
            "price": {
                "input_per_1m": profile.input_per_1m,
                "output_per_1m": profile.output_per_1m,
                "currency": "USD",
                "known": profile.price_known,
            },
            "budget": {
                "per_run_usd": float(getattr(self.settings, "budget_usd_per_run", 0.0)),
                "per_day_usd": float(getattr(self.settings, "budget_usd_per_day", 0.0)),
            },
            "usage": usage,
            "last_probe": self._last_probe,
            "last_error": self._last_error,
            "as_of": _now(),
        }

    # ---------- 客户端 ----------

    def build_client(
        self,
        profile_id: str | None = None,
        *,
        probe: bool = False,
    ) -> OpenAICompatibleClient:
        profile = self.get_profile(profile_id) if profile_id else self.current_profile()
        key = self._key_for(profile)
        if profile.api_key_required and not key:
            raise LLMNotConfigured(
                f"模型档位 {profile.id} 未配置 {profile.api_key_env}；"
                "请在服务端设置 Key 后再切换"
            )
        ledger = CostLedger(
            budget_per_run_usd=None if probe else self.settings.budget_usd_per_run,
            budget_per_day_usd=None if probe else self.settings.budget_usd_per_day,
            sink=None if self.cost_store is None else self.cost_store.record,
            profile_id=profile.id,
            provider=profile.provider,
        )
        return OpenAICompatibleClient(
            model=profile.model,
            api_key=key,
            base_url=profile.base_url,
            timeout_s=20.0 if probe else self.settings.llm_timeout_s,
            max_retries=0 if probe else self.settings.llm_max_retries,
            ledger=ledger,
            temperature=0.0,
            max_tokens=96 if probe else self.settings.llm_max_tokens,
            on_error=self._error_sink(profile.id),
        )

    def _error_sink(self, profile_id: str):
        def _record(exc: Exception) -> None:
            payload = classify_llm_error(exc)
            payload["at"] = _now()
            payload["profile_id"] = profile_id
            self._last_error = payload

        return _record

    def switch(self, profile_id: str) -> dict[str, Any]:
        profile = self.get_profile(profile_id)
        if profile.api_key_required and not self._key_for(profile):
            raise LLMNotConfigured(
                f"模型档位 {profile.id} 未配置 {profile.api_key_env}；"
                "请先在服务端设置 Key"
            )
        with self._lock:
            self._current_id = profile.id
            self._save_state(profile.id)
            self._last_error = None
        return self.status()

    # ---------- 切换前探测 ----------

    async def probe(self, profile_id: str, *, require_tools: bool = True) -> dict[str, Any]:
        profile = self.get_profile(profile_id)
        checks: list[dict[str, Any]] = []
        error: dict[str, Any] | None = None
        started = _now()
        client: OpenAICompatibleClient | None = None
        try:
            client = self.build_client(profile.id, probe=True)
            async with client:
                checks.append(await self._probe_basic(client, profile))
                checks.append(await self._probe_json(client, profile))
                if require_tools:
                    checks.append(await self._probe_tools(client, profile))
        except LLMError as exc:
            error = classify_llm_error(exc)
        except Exception as exc:  # noqa: BLE001 - 探测失败要转成结构化结果
            error = classify_llm_error(exc)
        finally:
            if client is not None:
                try:
                    await client.close()
                except Exception:  # noqa: BLE001
                    pass

        if error is None:
            for check in checks:
                if check.get("error"):
                    error = check["error"]
                    break
        required = [c for c in checks if not c.get("skipped")]
        passed = bool(required) and all(c.get("ok") for c in required) and error is None
        ledger = client.ledger if client is not None else None
        snap = ledger.snapshot() if ledger is not None else None
        result = {
            "profile_id": profile.id,
            "provider": profile.provider,
            "model": profile.model,
            "ok": passed,
            "checks": checks,
            "error": error,
            "prompt_tokens": snap.prompt_tokens if snap else 0,
            "completion_tokens": snap.completion_tokens if snap else 0,
            "cost_usd": round(snap.total_usd, 8) if snap else 0.0,
            "started_at": started,
            "finished_at": _now(),
        }
        self._last_probe = result
        if error:
            self._last_error = {**error, "at": result["finished_at"], "profile_id": profile.id}
        else:
            self._last_error = None
        return result

    async def _probe_basic(
        self, client: OpenAICompatibleClient, profile: LLMProfile
    ) -> dict[str, Any]:
        try:
            comp = await client.chat(
                [
                    Message(role="system", content="You are a connectivity probe. Reply with OK only."),
                    Message(role="user", content="ping"),
                ],
                temperature=0.0,
                # 推理型模型会先把 token 花在 reasoning_content 上；
                # 太小会把答案截断成空字符串，误判成“不可用”。
                max_tokens=128,
                ledger_tag=f"probe:{profile.id}:basic",
            )
            raw_message = ((comp.raw.get("choices") or [{}])[0].get("message") or {})
            visible = (comp.text or raw_message.get("reasoning_content") or "").strip()
            return {
                "name": "basic",
                "ok": bool(visible),
                "detail": visible[:80],
                "latency_ms": comp.latency_ms,
                "tokens": comp.usage.total_tokens,
                "cost_usd": round(comp.cost_usd, 8),
            }
        except LLMError as exc:
            return self._failed_check("basic", exc)

    async def _probe_json(
        self, client: OpenAICompatibleClient, profile: LLMProfile
    ) -> dict[str, Any]:
        try:
            comp = await client.chat(
                [
                    Message(
                        role="system",
                        content='Output strict JSON only, no markdown: {"ok": true}',
                    ),
                    Message(role="user", content="Return the JSON now."),
                ],
                temperature=0.0,
                max_tokens=512,
                ledger_tag=f"probe:{profile.id}:json",
            )
            data = _json_from_text(comp.text or "")
            return {
                "name": "json",
                "ok": data is not None,
                "detail": "JSON parsed" if data is not None else "模型未输出可解析 JSON",
                "latency_ms": comp.latency_ms,
                "tokens": comp.usage.total_tokens,
                "cost_usd": round(comp.cost_usd, 8),
            }
        except LLMError as exc:
            return self._failed_check("json", exc)

    async def _probe_tools(
        self, client: OpenAICompatibleClient, profile: LLMProfile
    ) -> dict[str, Any]:
        if not profile.supports_tools:
            return {
                "name": "tools",
                "ok": True,
                "skipped": True,
                "detail": "该档位标记为不支持工具调用",
            }
        tools = [
            {
                "type": "function",
                "function": {
                    "name": "ping",
                    "description": "Return pong. Call this tool when asked.",
                    "parameters": {"type": "object", "properties": {}},
                },
            }
        ]
        try:
            comp = await client.chat(
                [
                    Message(role="system", content="You must call the ping tool when asked."),
                    Message(role="user", content="Call ping now."),
                ],
                tools=tools,
                temperature=0.0,
                max_tokens=64,
                ledger_tag=f"probe:{profile.id}:tools",
            )
            return {
                "name": "tools",
                "ok": bool(comp.tool_calls),
                "detail": f"tool_calls={len(comp.tool_calls)}",
                "latency_ms": comp.latency_ms,
                "tokens": comp.usage.total_tokens,
                "cost_usd": round(comp.cost_usd, 8),
            }
        except LLMError as exc:
            return self._failed_check("tools", exc)

    @staticmethod
    def _failed_check(name: str, exc: LLMError) -> dict[str, Any]:
        payload = classify_llm_error(exc)
        return {
            "name": name,
            "ok": False,
            "detail": payload.get("message") or str(exc),
            "error": payload,
        }
