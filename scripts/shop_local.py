#!/usr/bin/env python3
"""本机零依赖启动购物演示：假 Redis + 4 个微服务。

用法：
    python scripts/shop_local.py            # 启动并打印地址
    python scripts/shop_local.py --open     # 启动后自动打开浏览器
    python scripts/shop_local.py --reset    # 清空本地订单/库存后启动

不依赖 Docker、Redis 或第三方包，端口默认 18081-18084。
"""
from __future__ import annotations

import argparse
import os
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "deploy" / "microservices" / "app"
DATA = ROOT / ".tmp" / "shop-local-data"
DEFAULT_PORTS = {"frontend": 18081, "carts": 18082, "catalogue": 18083, "orders": 18084}


class RedisHandler(socketserver.StreamRequestHandler):
    store: dict[str, str] = {}

    def handle(self):
        while True:
            try:
                line = self.rfile.readline()
                if not line:
                    return
                if line.strip().upper() == b"PING":
                    self.wfile.write(b"+PONG\r\n")
                    self.wfile.flush()
                    continue
                if not line.startswith(b"*"):
                    return
                parts = []
                for _ in range(int(line[1:].strip())):
                    size = int(self.rfile.readline()[1:].strip())
                    parts.append(self.rfile.read(size).decode())
                    self.rfile.read(2)
                cmd = parts[0].upper()
                if cmd == "SET":
                    self.store[parts[1]] = parts[2]
                    self.wfile.write(b"+OK\r\n")
                elif cmd == "GET":
                    value = self.store.get(parts[1])
                    if value is None:
                        self.wfile.write(b"$-1\r\n")
                    else:
                        raw = value.encode()
                        self.wfile.write(b"$%d\r\n" % len(raw) + raw + b"\r\n")
                elif cmd == "DEL":
                    self.wfile.write(b":%d\r\n" % (1 if self.store.pop(parts[1], None) else 0))
                else:
                    self.wfile.write(b"-ERR unsupported\r\n")
                self.wfile.flush()
            except Exception:
                return


class RedisServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def port_free(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) != 0


def wait_http(url: str, timeout: float = 20) -> None:
    end = time.time() + timeout
    while time.time() < end:
        try:
            with urllib.request.urlopen(url, timeout=1) as resp:
                resp.read(64)
                return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"服务未就绪：{url}")


def main() -> int:
    parser = argparse.ArgumentParser(description="本机启动购物演示")
    parser.add_argument("--open", action="store_true", help="启动后打开浏览器")
    parser.add_argument("--reset", action="store_true", help="清空本地 SQLite 数据")
    parser.add_argument("--frontend-port", type=int, default=DEFAULT_PORTS["frontend"])
    args = parser.parse_args()

    ports = dict(DEFAULT_PORTS)
    ports["frontend"] = args.frontend_port
    for name, port in ports.items():
        if not port_free(port):
            print(f"端口 {port}（{name}）已被占用，请先关闭占用进程或换 --frontend-port")
            return 1

    DATA.mkdir(parents=True, exist_ok=True)
    if args.reset:
        for name in ("catalogue.db", "orders.db"):
            path = DATA / name
            if path.exists():
                path.unlink()

    redis = RedisServer(("127.0.0.1", 0), RedisHandler)
    redis_port = redis.server_address[1]
    threading.Thread(target=redis.serve_forever, daemon=True).start()

    base = f"http://127.0.0.1:{ports['frontend']}"
    env = dict(os.environ)
    env.update({
        "SHOP_DATA_DIR": str(DATA),
        "SHOP_REDIS_HOST": "127.0.0.1",
        "SHOP_REDIS_PORT": str(redis_port),
        "SHOP_CATALOGUE_URL": f"http://127.0.0.1:{ports['catalogue']}",
        "SHOP_CARTS_URL": f"http://127.0.0.1:{ports['carts']}",
        "SHOP_ORDERS_URL": f"http://127.0.0.1:{ports['orders']}",
        "PYTHONUNBUFFERED": "1",
    })

    services = [
        ("ms-catalogue", ports["catalogue"], f"redis://127.0.0.1:{redis_port}"),
        ("ms-carts", ports["carts"],
         f"http://127.0.0.1:{ports['catalogue']},redis://127.0.0.1:{redis_port}"),
        ("ms-orders", ports["orders"],
         f"http://127.0.0.1:{ports['carts']},http://127.0.0.1:{ports['catalogue']}"),
        ("ms-frontend", ports["frontend"],
         f"http://127.0.0.1:{ports['carts']},http://127.0.0.1:{ports['catalogue']}"),
    ]
    procs: list[subprocess.Popen] = []
    try:
        for name, port, deps in services:
            service_env = dict(env, SERVICE_NAME=name, PORT=str(port), DEPENDENCIES=deps)
            procs.append(subprocess.Popen([sys.executable, "server.py"], cwd=APP, env=service_env))
        wait_http(base + "/api/products")
        wait_http(f"http://127.0.0.1:{ports['orders']}/shop/probe")
    except Exception as exc:
        print(f"启动失败：{exc}")
        for proc in procs:
            proc.terminate()
        redis.shutdown()
        return 1

    print("\n购物页面： " + base + "/shop")
    print("业务探针： " + f"http://127.0.0.1:{ports['orders']}/shop/probe")
    print("数据目录： " + str(DATA))
    print("按 Ctrl+C 停止\n")
    if args.open:
        webbrowser.open(base + "/shop")

    stopping = False

    def stop(*_args):
        nonlocal stopping
        if stopping:
            return
        stopping = True
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        redis.shutdown()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        while not stopping:
            time.sleep(0.5)
    finally:
        stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
