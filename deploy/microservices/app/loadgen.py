#!/usr/bin/env python3
"""真实购物流量：浏览商品 → 查看详情 → 加购 → 结算 → 查订单。

保留低频 /work 请求，确保旧 AIOps 回归仍有基础流量；
购物请求全部走 ms-frontend 的真实 API，不再只打 /work。
"""
import json
import random
import time
import urllib.error
import urllib.request

BASE = "http://ms-frontend:8081"
SID = "load-" + str(int(time.time()))


def call(method: str, path: str, payload: dict | None = None,
         headers: dict | None = None) -> tuple[int, dict]:
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=body, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Cookie", "shop_sid=" + SID)
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read(64 * 1024)
            return int(resp.status), json.loads(raw.decode() or "{}")
    except urllib.error.HTTPError as exc:
        return int(exc.code), {}
    except Exception:
        return 0, {}


def browse_once() -> None:
    # 每轮从空车开始：否则加购会累积，一次结算把库存成批买空
    call("DELETE", "/api/cart")
    code, data = call("GET", "/api/products")
    products = [p for p in (data.get("products") or []) if int(p.get("stock") or 0) >= 3]
    if not products:
        return
    sku = random.choice(products)["sku"]
    call("GET", "/api/products/" + sku)
    call("POST", "/api/cart/items", {"sku": sku, "quantity": 1})
    call("GET", "/api/cart")
    # 压低真实下单频率，避免演示库存被压测流量耗尽；库存 <3 时只浏览不下单
    if random.random() < 0.2:
        key = "load-" + str(int(time.time() * 1000))
        code, data = call("POST", "/api/orders", {}, {"Idempotency-Key": key})
        order = (data or {}).get("order") or {}
        if code == 200 and order.get("order_id"):
            call("GET", "/api/orders/" + order["order_id"])


while True:
    # 低频保留旧链路，避免 /work 指标断流
    try:
        with urllib.request.urlopen(BASE + "/work", timeout=5) as resp:
            resp.read(128)
    except Exception:
        pass
    try:
        browse_once()
    except Exception:
        pass
    time.sleep(10)
