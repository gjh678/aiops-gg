#!/usr/bin/env python3
"""极简流量发生器：每 2 秒打一次 frontend / orders，保证微服务指标有数据。"""
import time
import urllib.request

TARGETS = ("http://ms-frontend:8081/work", "http://ms-orders:8084/work")

while True:
    for url in TARGETS:
        try:
            with urllib.request.urlopen(url, timeout=5) as resp:
                resp.read(256)
        except Exception:
            pass
    time.sleep(2)
