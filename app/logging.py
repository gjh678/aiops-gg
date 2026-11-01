"""结构化日志。

为什么不用 print / 直接用 root logger：
- 后面要做 trace 回放与审计留痕，日志必须是机器可解析的（JSON 行）；
- 需要统一的 request_id / trace_id 注入点，否则排查 agent 行为时串不起来。
"""

import json
import logging
import sys
from datetime import datetime, timezone
from typing import Any

from app.config import get_settings


class JsonFormatter(logging.Formatter):
    """一行一个 JSON 对象：方便后续直接喂给 Loki / jq / 评测脚本。"""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # 业务侧通过 logger.info("...", extra={"trace_id": ...}) 注入的字段
        for key in ("trace_id", "run_id", "span", "tool", "step", "tokens", "cost_usd"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = f"{self.formatTime(record, '%H:%M:%S')} {record.levelname:<5} {record.name:<28} {record.getMessage()}"
        for key in ("trace_id", "run_id", "span", "tool", "step"):
            value = getattr(record, key, None)
            if value is not None:
                base += f" | {key}={value}"
        if record.exc_info:
            base += "\n" + self.formatException(record.exc_info)
        return base


def setup_logging(level: str | None = None, as_json: bool | None = None) -> None:
    settings = get_settings()
    level = (level or settings.log_level).upper()
    as_json = settings.log_json if as_json is None else as_json

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter() if as_json else TextFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    # 第三方库降噪
    for noisy in ("httpx", "httpcore", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(max(logging.WARNING, logging.getLevelName(level)))


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
