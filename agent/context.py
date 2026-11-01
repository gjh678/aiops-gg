"""上下文工程。

问题：一次诊断里，工具可能返回几十 KB 的日志或指标。全塞进上下文会：
1. 烧钱（token 线性增长）；
2. 挤掉更早的关键结论；
3. 模型被噪声淹没。

三种策略，可按场景切换：
- `truncate`：硬截断。最简单，但会丢信息。
- `summary`：只保留结构化摘要。省 token，但细节不可追。
- `reference`（默认）：摘要 + 原始数据落盘 + 引用。上下文占用从 O(数据量) 降到 O(结论数)，
  同时保留可回读能力 —— 这是能拿去讲的设计。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any


class ContextPolicy(str, Enum):
    TRUNCATE = "truncate"
    SUMMARY = "summary"
    REFERENCE = "reference"


@dataclass(slots=True)
class ObservationRef:
    ref_id: str
    path: str
    bytes: int
    preview: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "ref_id": self.ref_id,
            "bytes": self.bytes,
            "preview": self.preview,
            "path": self.path,
        }


class ObservationStore:
    """原始观测落盘。进程崩了也不丢，事后能回放。"""

    def __init__(self, root: str | Path = "artifacts/observations") -> None:
        self.root = Path(root)

    def save(self, run_id: str, step: int, tool: str, payload: Any) -> ObservationRef:
        text = json.dumps(payload, ensure_ascii=False, default=str, sort_keys=True)
        safe_tool = "".join(c if c.isalnum() or c in "-_" else "_" for c in tool)[:40]
        directory = self.root / run_id
        directory.mkdir(parents=True, exist_ok=True)
        file_path = directory / f"step{step:02d}_{safe_tool}.json"
        file_path.write_text(text, encoding="utf-8")
        return ObservationRef(
            ref_id=hashlib.sha1(text.encode("utf-8")).hexdigest()[:10],
            path=str(file_path),
            bytes=len(text.encode("utf-8")),
            preview=text[:200],
        )

    def load(self, path: str) -> Any:
        return json.loads(Path(path).read_text(encoding="utf-8"))


def estimate_tokens(text: str) -> int:
    """粗估。中文约 1.5 字/token，英文约 4 字符/token，取 3 作为折中。"""
    return max(1, len(text) // 3)


def summarize_payload(payload: dict[str, Any], limit: int = 600) -> str:
    """保留骨架、丢掉长列表。

    规则：
    - 顶层标量全留（ok / error / latency_ms / meta）；
    - data 里的数字字段全留（count / total / series_count …）；
    - 列表只留前 2 条，并标注总长度。
    """
    out: dict[str, Any] = {"ok": payload.get("ok")}
    if payload.get("error"):
        out["error"] = str(payload["error"])[:300]

    data = payload.get("data")
    if isinstance(data, dict):
        slim: dict[str, Any] = {}
        for key, value in data.items():
            if isinstance(value, (int, float, bool, str)) and len(str(value)) < 300:
                slim[key] = value
            elif isinstance(value, list):
                slim[f"{key}_count"] = len(value)
                if value:
                    slim[key] = value[:2]
            elif isinstance(value, dict):
                slim[key] = {k: v for k, v in list(value.items())[:6]}
        out["data"] = slim
    elif data is not None:
        out["data"] = str(data)[:300]

    if payload.get("truncated"):
        out["truncated"] = True

    text = json.dumps(out, ensure_ascii=False, default=str)
    if len(text) > limit:
        text = text[:limit] + f"...[摘要截断，原 {len(text)} 字符]"
    return text


def build_observation_text(
    payload: dict[str, Any],
    *,
    tool: str,
    policy: ContextPolicy = ContextPolicy.REFERENCE,
    store: ObservationStore | None = None,
    run_id: str = "",
    step: int = 0,
    limit: int = 1500,
) -> str:
    """把工具返回转成可以进上下文的一段文本。"""
    raw = json.dumps(payload, ensure_ascii=False, default=str)
    if len(raw) <= limit:
        return raw

    if policy is ContextPolicy.TRUNCATE:
        return raw[:limit] + f"...[已截断，原始 {len(raw)} 字符]"

    if policy is ContextPolicy.SUMMARY:
        return summarize_payload(payload, limit)

    # REFERENCE：摘要 + 落盘引用
    ref = store.save(run_id or "unknown", step, tool, payload) if store else None
    payload_out = {
        "summary": summarize_payload(payload, max(300, limit // 2)),
        "truncated": True,
        "raw_chars": len(raw),
    }
    if ref is not None:
        payload_out["full_ref"] = ref.to_dict()
        payload_out["hint"] = "原始观测已落盘；需要细节时读取 full_ref.path"
    return json.dumps(payload_out, ensure_ascii=False)
