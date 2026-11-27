# -*- coding: utf-8 -*-
"""微服务靶场：依赖检查必须验业务端点，不能验浅层 /health。

背景：/health 永远 200，哪怕 redis 已经挂了。如果 /work 只查下游 /health，
订单业务探针就会在 redis 宕机时误判「下单正常」，任务二直接失效。
"""

from __future__ import annotations

import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

SERVER_PATH = Path(__file__).resolve().parents[1] / "deploy" / "microservices" / "app" / "server.py"


def load_server_module():
    spec = importlib.util.spec_from_file_location("ms_bench_server", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def endpoint():
    state = {"work_status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/health":
                code, body = 200, {"status": "ok"}
            else:
                code = int(state["work_status"])
                body = {"status": "ok" if code == 200 else "degraded"}
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", state
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def test_dependency_check_uses_business_endpoint_not_shallow_health(endpoint):
    url, state = endpoint
    module = load_server_module()

    ok, _latency = module._check_http(url, 0.5)
    assert ok is True                     # /work 健康 → 依赖可用

    state["work_status"] = 502            # /health 仍是 200，但业务已降级
    ok, _latency = module._check_http(url, 0.5)
    assert ok is False