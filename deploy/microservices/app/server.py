#!/usr/bin/env python3
"""轻量微服务演示节点：健康检查、依赖调用、Prometheus 指标、故障注入控制面。

只依赖 Python 标准库，镜像用 python:3.11-alpine，单容器内存上限 64MB。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

# 兼容按文件路径加载（测试）和容器内直接运行两种方式
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import shop  # noqa: E402
import shop_ui  # noqa: E402

SERVICE = os.environ.get("SERVICE_NAME", "ms-service")
PORT = int(os.environ.get("PORT", "8080"))
DEPS = [d.strip() for d in os.environ.get("DEPENDENCIES", "").split(",") if d.strip()]
STATE = {
    "latency_ms": int(os.environ.get("LATENCY_MS", "0")),
    "fail": os.environ.get("FAIL_MODE", "0") == "1",
}
LOCK = threading.Lock()
REQUESTS: dict[tuple[str, str], int] = defaultdict(int)
DURATION_SUM: dict[str, float] = defaultdict(float)
DURATION_COUNT: dict[str, int] = defaultdict(int)
DEP_UP: dict[str, int] = defaultdict(lambda: 1)
DEP_LATENCY: dict[str, float] = defaultdict(float)


def _metric_path(path: str) -> str:
    """把订单 ID 归一化，避免 Prometheus 标签高基数。"""
    parts = [p for p in path.strip("/").split("/") if p]
    if len(parts) >= 3 and parts[0] == "api" and parts[1] == "orders":
        if len(parts) >= 4 and parts[3] in {"pay", "cancel"}:
            return f"/api/orders/:id/{parts[3]}"
        if len(parts) == 3:
            return "/api/orders/:id"
    return path


def _record(path: str, code: int, seconds: float) -> None:
    with LOCK:
        REQUESTS[(path, str(code))] += 1
        DURATION_SUM[path] += seconds
        DURATION_COUNT[path] += 1


def _check_http(url: str, timeout: float) -> tuple[bool, float]:
    started = time.perf_counter()
    try:
        # 必须验下游的业务端点：/health 永远 200，redis 挂了也看不出来。
        # /work 会继续向下游递归，整条链路可用才返回 200。
        with urllib.request.urlopen(url.rstrip("/") + "/work", timeout=timeout) as resp:
            resp.read(256)
        ok = resp.status == 200
    except Exception:
        ok = False
    return ok, (time.perf_counter() - started) * 1000


def _check_redis(url: str, timeout: float) -> tuple[bool, float]:
    started = time.perf_counter()
    parsed = urlparse(url)
    host = parsed.hostname or "ms-redis"
    port = parsed.port or 6379
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.sendall(b"PING\r\n")
            data = sock.recv(64)
        ok = b"PONG" in data
    except Exception:
        ok = False
    return ok, (time.perf_counter() - started) * 1000


def _check_dep(dep: str) -> tuple[bool, float]:
    timeout = 1.0
    if dep.startswith("redis://"):
        return _check_redis(dep, timeout)
    return _check_http(dep, timeout)


def _metrics() -> str:
    lines = [
        "# HELP ms_requests_total Total HTTP requests.",
        "# TYPE ms_requests_total counter",
    ]
    with LOCK:
        for (path, code), count in sorted(REQUESTS.items()):
            lines.append(
                f'ms_requests_total{{service="{SERVICE}",path="{path}",code="{code}"}} {count}'
            )
        lines += [
            "# HELP ms_request_duration_seconds Request duration.",
            "# TYPE ms_request_duration_seconds summary",
        ]
        for path, total in sorted(DURATION_SUM.items()):
            lines.append(
                f'ms_request_duration_seconds_sum{{service="{SERVICE}",path="{path}"}} {total:.6f}'
            )
            lines.append(
                f'ms_request_duration_seconds_count{{service="{SERVICE}",path="{path}"}} '
                f"{DURATION_COUNT[path]}"
            )
        lines += [
            "# HELP ms_dependency_up Dependency reachability (1=up, 0=down).",
            "# TYPE ms_dependency_up gauge",
        ]
        for dep, up in sorted(DEP_UP.items()):
            lines.append(f'ms_dependency_up{{service="{SERVICE}",dependency="{dep}"}} {up}')
        lines += [
            "# HELP ms_dependency_latency_ms Dependency latency in milliseconds.",
            "# TYPE ms_dependency_latency_ms gauge",
        ]
        for dep, latency in sorted(DEP_LATENCY.items()):
            lines.append(
                f'ms_dependency_latency_ms{{service="{SERVICE}",dependency="{dep}"}} {latency:.2f}'
            )
    return "\n".join(lines) + "\n"


class Handler(BaseHTTPRequestHandler):
    server_version = "ms-demo/1.0"

    def log_message(self, fmt, *args):
        return

    def _send(self, code: int, body: bytes, content_type: str = "application/json",
              extra: dict[str, str] | None = None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _serve_shop(self, method: str, started: float):
        """购物闭环路由；/work 不经过这里，保证旧回归不变。"""
        parsed = urlparse(self.path)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except ValueError:
            self._send(400, json.dumps({"error": "请求体不是合法 JSON"}, ensure_ascii=False).encode("utf-8"))
            _record(parsed.path, 400, time.perf_counter() - started)
            return
        headers = {key: value for key, value in self.headers.items()}
        code, payload, extra = shop.dispatch(
            SERVICE, method, parsed.path, parsed.query, headers, body
        )
        self._send(code, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8", extra)
        _record(_metric_path(parsed.path), code, time.perf_counter() - started)

    def do_GET(self):
        started = time.perf_counter()
        parsed = urlparse(self.path)
        if parsed.path == "/metrics":
            self._send(200, _metrics().encode(), "text/plain; version=0.0.4")
            return
        if parsed.path == "/health":
            self._send(200, json.dumps({"service": SERVICE, "status": "ok"}).encode())
            return
        if parsed.path == "/admin/latency":
            qs = parse_qs(parsed.query)
            try:
                STATE["latency_ms"] = max(0, min(10000, int(qs.get("ms", ["0"])[0])))
            except ValueError:
                self._send(400, b'{"error":"ms must be integer"}')
                return
            self._send(200, json.dumps({"latency_ms": STATE["latency_ms"]}).encode())
            return
        if parsed.path == "/admin/fail":
            qs = parse_qs(parsed.query)
            STATE["fail"] = qs.get("on", ["0"])[0] == "1"
            self._send(200, json.dumps({"fail": STATE["fail"]}).encode())
            return
        if parsed.path == "/shop" and SERVICE == "ms-frontend":
            self._send(200, shop_ui.page().encode("utf-8"), "text/html; charset=utf-8")
            return
        if (parsed.path.startswith(("/api/", "/shop/", "/internal/"))
                or parsed.path.startswith("/admin/shop-")):
            self._serve_shop("GET", started)
            return
        if parsed.path in {"/", "/work"}:
            self._handle_work(started)
            return
        self._send(404, b'{"error":"not found"}')

    def do_POST(self):
        started = time.perf_counter()
        self._serve_shop("POST", started)

    def do_PATCH(self):
        started = time.perf_counter()
        self._serve_shop("PATCH", started)

    def do_DELETE(self):
        started = time.perf_counter()
        self._serve_shop("DELETE", started)

    def _handle_work(self, started: float):
        if STATE["fail"]:
            _record("/work", 500, time.perf_counter() - started)
            self._send(500, json.dumps({"service": SERVICE, "error": "injected failure"}).encode())
            return
        if STATE["latency_ms"]:
            time.sleep(STATE["latency_ms"] / 1000)

        deps: dict[str, dict] = {}
        all_ok = True
        for dep in DEPS:
            ok, latency = _check_dep(dep)
            deps[dep] = {"ok": ok, "latency_ms": round(latency, 1)}
            with LOCK:
                DEP_UP[dep] = 1 if ok else 0
                DEP_LATENCY[dep] = latency
            all_ok = all_ok and ok

        code = 200 if all_ok else 502
        _record("/work", code, time.perf_counter() - started)
        self._send(code, json.dumps({
            "service": SERVICE,
            "status": "ok" if all_ok else "degraded",
            "deps": deps,
        }).encode())


if __name__ == "__main__":
    try:
        shop.ensure_schema()
    except Exception as exc:  # noqa: BLE001 - 数据卷未挂好时仍保留 /work 演示
        print(f"shop schema init skipped: {exc}", flush=True)
    server = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    print(f"{SERVICE} listening on :{PORT}, deps={DEPS}", flush=True)
    server.serve_forever()
