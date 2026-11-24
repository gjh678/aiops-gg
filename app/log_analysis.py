# -*- coding: utf-8 -*-
"""P1 · 只读日志分析。

只读取指定 Docker 容器的最近日志，做受限摘要和错误模式统计：
- 不执行 shell，不拼接用户输入到 shell；
- 只接受容器名白名单格式；
- 限制 tail 和 since；
- 对常见 Token、密码、Authorization 做脱敏；
- 不把全量日志直接塞给模型。
"""

from __future__ import annotations

import hashlib
import re
import subprocess
from datetime import datetime
from typing import Any

CONTAINER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
MAX_TAIL = 500
DEFAULT_TAIL = 200
DEFAULT_SINCE = "15m"
_SINCE_RE = re.compile(r"^\d{1,4}[smhd]$")
_SENSITIVE_RE = re.compile(
    r"(?i)(access[_-]?token|token|api[_-]?key|password|passwd|secret|authorization)"
    r"(\s*[:=]\s*|\s+bearer\s+)([^\s,;]+)"
)
_BEARER_RE = re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/-]+=*")
_ERROR_WORDS = re.compile(r"(?i)\b(error|exception|fatal|panic|traceback|failed|failure)\b")
_WARN_WORDS = re.compile(r"(?i)\b(warn|warning|timeout|refused|unavailable|retry)\b")


def _redact(line: str) -> str:
    line = _SENSITIVE_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}<redacted>", line)
    line = _BEARER_RE.sub("Bearer <redacted>", line)
    return line[:400]


def _validate(container: str, tail: int, since: str) -> str:
    if not CONTAINER_RE.fullmatch(container):
        return "容器名不合法"
    if not 1 <= int(tail) <= MAX_TAIL:
        return f"tail 必须在 1-{MAX_TAIL}"
    if not _SINCE_RE.fullmatch(since):
        return "since 必须是 1-9999 加 s/m/h/d，例如 15m"
    return ""


def analyze_docker_logs(
    container: str,
    *,
    tail: int = DEFAULT_TAIL,
    since: str = DEFAULT_SINCE,
    timeout_s: float = 5.0,
    runner: Any = None,
) -> dict[str, Any]:
    """读取 Docker 日志并返回脱敏摘要；runner 可注入测试。"""
    container = str(container or "").strip()
    invalid = _validate(container, tail, since)
    if invalid:
        return {
            "status": "missing",
            "container": container,
            "error": invalid,
            "line_count": 0,
            "error_lines": 0,
            "warning_lines": 0,
            "patterns": [],
            "sample": [],
        }

    cmd = ["docker", "logs", "--timestamps", "--tail", str(int(tail)), "--since", since, container]
    run = runner or subprocess.run
    try:
        proc = run(cmd, text=True, capture_output=True, timeout=timeout_s)
    except FileNotFoundError:
        return _result("missing", container, "Docker CLI 不可用")
    except subprocess.TimeoutExpired:
        return _result("missing", container, "docker logs 超时")
    except Exception as exc:  # noqa: BLE001
        return _result("missing", container, f"{type(exc).__name__}: {exc}")

    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "docker logs 失败").strip()
        status = "missing" if "No such container" in err else "anomaly"
        return _result(status, container, err[:300])

    raw_lines = (proc.stdout or "").splitlines()
    lines = [_redact(x) for x in raw_lines if x.strip()]
    errors = [x for x in lines if _ERROR_WORDS.search(x)]
    warnings = [x for x in lines if _WARN_WORDS.search(x)]
    counts: dict[str, int] = {}
    for line in lines:
        m = _ERROR_WORDS.search(line)
        if m:
            counts[m.group(1).lower()] = counts.get(m.group(1).lower(), 0) + 1
    evidence = "log-" + hashlib.sha256(
        f"{container}|{since}|{len(lines)}|{len(errors)}|{len(warnings)}".encode("utf-8")
    ).hexdigest()[:16]
    return {
        "status": "ok",
        "container": container,
        "since": since,
        "tail": int(tail),
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "line_count": len(lines),
        "error_lines": len(errors),
        "warning_lines": len(warnings),
        "patterns": [{"pattern": k, "count": v} for k, v in sorted(counts.items(), key=lambda x: -x[1])[:10]],
        "sample": (errors[-20:] if errors else lines[-20:]),
        "evidence_id": evidence,
        "note": "只读日志摘要，已做基础脱敏；不能替代完整日志审计。",
    }


def _result(status: str, container: str, error: str) -> dict[str, Any]:
    return {
        "status": status,
        "container": container,
        "error": error,
        "line_count": 0,
        "error_lines": 0,
        "warning_lines": 0,
        "patterns": [],
        "sample": [],
    }
