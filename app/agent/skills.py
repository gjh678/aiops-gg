"""Skill / Expert manifest 读取与校验。

这是轻量契约层：不改变现有工具注册和运行时，只把专家可使用的工具、
权限和 MCP 扩展点显式化，便于后续做版本化和审计。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.agent.registry import registry

MANIFEST_PATH = Path(__file__).resolve().parents[2] / "skills" / "manifest.json"


def load_manifest() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    known = {spec.name for spec in registry.specs()}
    errors: list[str] = []
    for expert in data.get("experts", []):
        expert_id = expert.get("id") or "unknown"
        if not expert.get("name"):
            errors.append(f"{expert_id}: 缺少 name")
        for tool in expert.get("tools", []):
            if tool not in known:
                errors.append(f"{expert_id}: 工具未注册 {tool}")
    data["validation"] = {"ok": not errors, "errors": errors}
    return data
