#!/usr/bin/env python3
"""真实购物闭环：商品 / 库存 / 购物车 / 订单 / 模拟支付 / 业务探针。

约束（与赛前方案一致）：
- 只用 Python 标准库，镜像仍是 python:3.11-alpine，不新增容器、不装 redis 包；
- /work 链路一字不改，旧 AIOps 回归和盲测不退化；
- 故障开关只放进程内存，重启容器即清除（平台写动作白名单只有 restart/start/stop）；
- 不接真实支付，只模拟 paid / timeout / declined 三种结果；
- 探针订单 is_probe=true，采样后删单 + 回滚库存，不污染真实订单。
"""
from __future__ import annotations

import json
import os
import socket
import sqlite3
import threading
import time
import uuid
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import parse_qs, urlparse

ROLE = os.environ.get("SERVICE_NAME", "")
DATA_DIR = os.environ.get("SHOP_DATA_DIR", "/data")
CATALOGUE_DB = os.path.join(DATA_DIR, "catalogue.db")
ORDERS_DB = os.path.join(DATA_DIR, "orders.db")
REDIS_HOST = os.environ.get("SHOP_REDIS_HOST", "ms-redis")
REDIS_PORT = int(os.environ.get("SHOP_REDIS_PORT", "6379"))
CATALOGUE_URL = os.environ.get("SHOP_CATALOGUE_URL", "http://ms-catalogue:8083")
CARTS_URL = os.environ.get("SHOP_CARTS_URL", "http://ms-carts:8082")
ORDERS_URL = os.environ.get("SHOP_ORDERS_URL", "http://ms-orders:8084")
FRONTEND_URL = os.environ.get("SHOP_FRONTEND_URL", "http://ms-frontend:8081")

CART_TTL = 604800  # 7 天
COOKIE_NAME = "shop_sid"
PROBE_SKU = "PROBE-001"
PROBE_GUEST = "probe-"

# 故障开关：只存在进程内存里。docker restart 之后自动回到 ""。
STATE: dict[str, Any] = {"fault": ""}
LOCK = threading.RLock()

SEED_PRODUCTS = [
    ("SKU-1001", "轻量冲锋衣", "防风透气，适合日常通勤", 29900, 24),
    ("SKU-1002", "城市双肩包", "15.6 寸笔记本仓，防泼水", 18900, 16),
    ("SKU-1003", "保温随行杯", "316 不锈钢，500ml", 8900, 40),
    ("SKU-1004", "无线耳机", "主动降噪，续航 30 小时", 39900, 12),
    (PROBE_SKU, "探针测试商品", "仅用于业务探针，不下架", 100, 100000),
]

FAULT_MODES = {
    "", "order_500", "payment_timeout", "payment_declined",
    "stock_conflict", "carts_latency",
}

# 真实业务文案，不出现 injected failure / fault / injected 等字样
FAULT_TEXT = {
    "order_500": "订单服务暂时不可用，请稍后重试",
    "payment_timeout": "支付处理超时，订单未生效",
    "payment_declined": "支付被拒绝，请更换支付方式",
    "stock_conflict": "商品库存不足，下单失败",
}


# --------------------------------------------------------------------------
# Redis：标准库手写 RESP，避免引入第三方包
# --------------------------------------------------------------------------
def _redis_cmd(*parts: Any) -> Any:
    chunks = [f"*{len(parts)}\r\n".encode()]
    for part in parts:
        raw = str(part).encode()
        chunks.append(f"${len(raw)}\r\n".encode() + raw + b"\r\n")
    with socket.create_connection((REDIS_HOST, REDIS_PORT), timeout=1.5) as sock:
        sock.sendall(b"".join(chunks))
        stream = sock.makefile("rb")
        line = stream.readline()
        if line.startswith(b"+"):
            return line.strip()[1:].decode()
        if line.startswith(b":"):
            return int(line[1:])
        if line.startswith(b"$"):
            size = int(line[1:])
            if size < 0:
                return None
            data = stream.read(size)
            stream.read(2)
            return data.decode()
        if line.startswith(b"-"):
            raise RuntimeError(line.strip().decode())
        raise RuntimeError("无法识别的缓存响应")


def cart_get(sid: str) -> dict[str, int]:
    try:
        raw = _redis_cmd("GET", f"cart:{sid}")
        value = json.loads(raw) if raw else {}
        return {str(k): int(v) for k, v in value.items() if int(v) > 0}
    except Exception:
        return {}


def cart_set(sid: str, items: dict[str, int]) -> None:
    items = {k: int(v) for k, v in items.items() if int(v) > 0}
    if items:
        _redis_cmd("SET", f"cart:{sid}", json.dumps(items), "EX", CART_TTL)
    else:
        _redis_cmd("DEL", f"cart:{sid}")


# --------------------------------------------------------------------------
# SQLite：可写 volume，可备份 / 可重置
# --------------------------------------------------------------------------
def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=5.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def ensure_schema() -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    if ROLE == "ms-catalogue":
        with _connect(CATALOGUE_DB) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS products ("
                "sku TEXT PRIMARY KEY, name TEXT NOT NULL, description TEXT NOT NULL, "
                "price_cents INTEGER NOT NULL, stock INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1)"
            )
            for sku, name, desc, price, stock in SEED_PRODUCTS:
                conn.execute(
                    "INSERT OR IGNORE INTO products(sku,name,description,price_cents,stock,active) "
                    "VALUES(?,?,?,?,?,1)", (sku, name, desc, price, stock)
                )
    if ROLE == "ms-orders":
        with _connect(ORDERS_DB) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS orders ("
                "order_id TEXT PRIMARY KEY, guest_id TEXT NOT NULL, items TEXT NOT NULL, "
                "total_cents INTEGER NOT NULL, status TEXT NOT NULL, payment_status TEXT NOT NULL, "
                "idempotency_key TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, is_probe INTEGER NOT NULL DEFAULT 0)"
            )
            columns = {row[1] for row in conn.execute("PRAGMA table_info(orders)")}
            for name, ddl in (
                ("payment_method", "TEXT NOT NULL DEFAULT ''"),
                ("paid_at", "TEXT NOT NULL DEFAULT ''"),
                ("updated_at", "TEXT NOT NULL DEFAULT ''"),
                ("stock_released", "INTEGER NOT NULL DEFAULT 0"),
            ):
                if name not in columns:
                    conn.execute(f"ALTER TABLE orders ADD COLUMN {name} {ddl}")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS payments ("
                "payment_id TEXT PRIMARY KEY, order_id TEXT NOT NULL, amount_cents INTEGER NOT NULL, "
                "method TEXT NOT NULL, status TEXT NOT NULL, message TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_payments_order ON payments(order_id)")


def reset_data() -> None:
    """重置本机数据卷（演示前清理用）。"""
    if ROLE == "ms-catalogue":
        with _connect(CATALOGUE_DB) as conn:
            conn.execute("DELETE FROM products")
            for sku, name, desc, price, stock in SEED_PRODUCTS:
                conn.execute(
                    "INSERT INTO products(sku,name,description,price_cents,stock,active) "
                    "VALUES(?,?,?,?,?,1)", (sku, name, desc, price, stock)
                )
    if ROLE == "ms-orders":
        with _connect(ORDERS_DB) as conn:
            conn.execute("DELETE FROM orders")


def products() -> list[dict[str, Any]]:
    with _connect(CATALOGUE_DB) as conn:
        rows = conn.execute(
            "SELECT sku,name,description,price_cents,stock,active FROM products WHERE active=1 ORDER BY sku"
        ).fetchall()
    return [dict(r) for r in rows]


def product(sku: str) -> dict[str, Any] | None:
    with _connect(CATALOGUE_DB) as conn:
        row = conn.execute(
            "SELECT sku,name,description,price_cents,stock,active FROM products WHERE sku=?", (sku,)
        ).fetchone()
    return dict(row) if row else None


def stock_reserve(items: dict[str, int]) -> tuple[bool, list[dict[str, Any]], str]:
    """单事务：校验 → 扣减。返回 (是否成功, 商品快照, 失败原因)。"""
    conn = _connect(CATALOGUE_DB)
    try:
        conn.execute("BEGIN IMMEDIATE")
        snapshot: list[dict[str, Any]] = []
        for sku, qty in items.items():
            row = conn.execute(
                "SELECT sku,name,price_cents,stock,active FROM products WHERE sku=?", (sku,)
            ).fetchone()
            if row is None or not row["active"]:
                conn.rollback()
                return False, [], "商品不存在或已下架，下单失败"
            if row["stock"] < qty:
                conn.rollback()
                return False, [], "商品库存不足，下单失败"
            snapshot.append({"sku": sku, "name": row["name"],
                             "price_cents": row["price_cents"], "quantity": qty})
        for sku, qty in items.items():
            cur = conn.execute(
                "UPDATE products SET stock=stock-? WHERE sku=? AND stock>=?", (qty, sku, qty)
            )
            if cur.rowcount != 1:
                conn.rollback()
                return False, [], "商品库存不足，下单失败"
        conn.commit()
        return True, snapshot, ""
    except sqlite3.Error as exc:
        conn.rollback()
        return False, [], f"库存服务暂时不可用：{exc}"
    finally:
        conn.close()


def stock_release(items: list[dict[str, Any]]) -> None:
    conn = _connect(CATALOGUE_DB)
    try:
        conn.execute("BEGIN IMMEDIATE")
        for item in items:
            conn.execute(
                "UPDATE products SET stock=stock+? WHERE sku=?", (item["quantity"], item["sku"])
            )
        conn.commit()
    finally:
        conn.close()


# --------------------------------------------------------------------------
# 订单与模拟支付
# --------------------------------------------------------------------------
def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()) + "Z"


def order_find_by_idem(key: str) -> dict[str, Any] | None:
    with _connect(ORDERS_DB) as conn:
        row = conn.execute("SELECT * FROM orders WHERE idempotency_key=?", (key,)).fetchone()
    return _order_dict(row) if row else None


def order_get(order_id: str, guest_id: str | None = None) -> dict[str, Any] | None:
    with _connect(ORDERS_DB) as conn:
        if guest_id:
            row = conn.execute(
                "SELECT * FROM orders WHERE order_id=? AND guest_id=?", (order_id, guest_id)
            ).fetchone()
        else:
            row = conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
    return _order_dict(row) if row else None


def _order_dict(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    data["items"] = json.loads(data["items"])
    data["is_probe"] = bool(data["is_probe"])
    data["stock_released"] = bool(data.get("stock_released"))
    return data


def order_insert(order: dict[str, Any]) -> None:
    with _connect(ORDERS_DB) as conn:
        conn.execute(
            "INSERT OR IGNORE INTO orders(order_id,guest_id,items,total_cents,status,"
            "payment_status,idempotency_key,created_at,is_probe,payment_method,paid_at,"
            "updated_at,stock_released) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (order["order_id"], order["guest_id"], json.dumps(order["items"]),
             order["total_cents"], order["status"], order["payment_status"],
             order["idempotency_key"], order["created_at"], int(order["is_probe"]),
             order.get("payment_method", ""), order.get("paid_at", ""),
             order.get("updated_at", order["created_at"]), int(order.get("stock_released", False))),
        )


def order_update(order_id: str, **fields: Any) -> None:
    allowed = {"status", "payment_status", "payment_method", "paid_at",
               "updated_at", "stock_released"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return
    sql = "UPDATE orders SET " + ", ".join(f"{k}=?" for k in updates) + " WHERE order_id=?"
    with _connect(ORDERS_DB) as conn:
        conn.execute(sql, (*updates.values(), order_id))


def payment_insert(payment: dict[str, Any]) -> None:
    with _connect(ORDERS_DB) as conn:
        conn.execute(
            "INSERT INTO payments(payment_id,order_id,amount_cents,method,status,message,created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (payment["payment_id"], payment["order_id"], payment["amount_cents"],
             payment["method"], payment["status"], payment["message"], payment["created_at"]),
        )


def payments_for(order_id: str) -> list[dict[str, Any]]:
    with _connect(ORDERS_DB) as conn:
        rows = conn.execute(
            "SELECT * FROM payments WHERE order_id=? ORDER BY created_at, payment_id", (order_id,)
        ).fetchall()
    return [dict(row) for row in rows]


def _with_payments(order: dict[str, Any]) -> dict[str, Any]:
    order["payments"] = payments_for(order["order_id"])
    return order


def list_orders(guest_id: str, limit: int = 20) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 100))
    with _connect(ORDERS_DB) as conn:
        rows = conn.execute(
            "SELECT * FROM orders WHERE guest_id=? AND is_probe=0 "
            "ORDER BY created_at DESC, order_id DESC LIMIT ?", (guest_id, limit)
        ).fetchall()
    return [_with_payments(_order_dict(row)) for row in rows]


def order_remove(order_id: str) -> None:
    """探针清理：订单和付款记录一起删，避免 payments 表膨胀。"""
    with _connect(ORDERS_DB) as conn:
        conn.execute("DELETE FROM payments WHERE order_id=?", (order_id,))
        conn.execute("DELETE FROM orders WHERE order_id=?", (order_id,))


def order_cancel(order_id: str, status: str = "cancelled") -> dict[str, Any] | None:
    with _connect(ORDERS_DB) as conn:
        conn.execute("UPDATE orders SET status=? WHERE order_id=?", (status, order_id))
        row = conn.execute("SELECT * FROM orders WHERE order_id=?", (order_id,)).fetchone()
    return _order_dict(row) if row else None


def simulate_payment() -> tuple[str, str, bool]:
    """返回 (订单状态, 支付状态, 是否成功)。故障开关只影响本进程。"""
    fault = STATE["fault"]
    if fault == "payment_timeout":
        return "payment_failed", "timeout", False
    if fault == "payment_declined":
        return "payment_failed", "declined", False
    return "paid", "paid", True


# --------------------------------------------------------------------------
# 跨服务调用（可替换，便于测试）
# --------------------------------------------------------------------------
def call_service(base: str, method: str, path: str, payload: dict | None = None,
                 headers: dict | None = None, timeout: float = 3.0) -> tuple[int, dict]:
    url = base.rstrip("/") + path
    body = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(64 * 1024)
            return int(resp.status), json.loads(raw.decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read(4096)
        try:
            return int(exc.code), json.loads(raw.decode() or "{}")
        except ValueError:
            return int(exc.code), {"error": "上游服务返回异常"}
    except Exception as exc:
        return 502, {"error": f"上游服务不可达：{type(exc).__name__}"}


# --------------------------------------------------------------------------
# 结算：读购物车 → 校验/扣库存 → 建单 → 模拟支付 → 失败回滚
# --------------------------------------------------------------------------
PAY_METHODS = {"balance", "card", "cod"}


def create_draft(sid: str, idem_key: str, is_probe: bool = False,
                 items_override: dict[str, int] | None = None) -> tuple[int, dict[str, Any]]:
    """创建待支付订单：扣库存、落订单，但先不支付，等付款页确认。"""
    existing = order_find_by_idem(idem_key)
    if existing:
        return 200, {"status": existing["status"], "order": _with_payments(existing),
                     "idempotent": True, "stock_held": existing["status"] == "pending_payment"}

    if STATE["fault"] == "order_500":
        return 500, {"status": "degraded", "error": FAULT_TEXT["order_500"]}

    cookie = f"{COOKIE_NAME}={sid}"
    if items_override is not None:
        items = dict(items_override)
    else:
        code, cart = call_service(CARTS_URL, "GET", "/api/cart", headers={"Cookie": cookie})
        if code != 200:
            return 502, {"status": "degraded", "error": "购物车服务暂时不可用，请稍后重试"}
        items = {str(k): int(v) for k, v in (cart.get("items") or {}).items() if int(v) > 0}
    if not items:
        return 400, {"status": "degraded", "error": "购物车是空的，请先添加商品"}

    if STATE["fault"] == "stock_conflict":
        return 409, {"status": "degraded", "error": FAULT_TEXT["stock_conflict"], "stock_held": False}

    ok, snapshot, reason = call_stock("reserve", items)
    if not ok:
        return 409, {"status": "degraded", "error": reason, "stock_held": False}
    total = sum(x["price_cents"] * x["quantity"] for x in snapshot)
    now = _now()
    order = {
        "order_id": "ORD-" + uuid.uuid4().hex[:12].upper(),
        "guest_id": sid,
        "items": snapshot,
        "total_cents": total,
        "status": "pending_payment",
        "payment_status": "pending",
        "payment_method": "",
        "idempotency_key": idem_key,
        "created_at": now,
        "updated_at": now,
        "paid_at": "",
        "is_probe": bool(is_probe),
        "stock_released": False,
    }
    order_insert(order)
    return 200, {"status": "pending_payment", "order": _with_payments(order), "stock_held": True}


def pay_order(order_id: str, sid: str, method: str = "balance") -> tuple[int, dict[str, Any]]:
    """付款页确认支付：模拟支付三态；失败回滚库存，成功清空购物车。"""
    method = method if method in PAY_METHODS else "balance"
    order = order_get(order_id, sid)
    if not order:
        return 404, {"status": "not_found", "error": "订单不存在"}
    if order["status"] == "paid":
        payments = payments_for(order_id)
        return 200, {"status": "ok", "order": _with_payments(order),
                     "payment": payments[-1] if payments else None,
                     "idempotent": True, "stock_held": True}
    if order["status"] == "cancelled":
        return 409, {"status": "cancelled", "error": "订单已取消，不能支付"}
    if order["status"] == "payment_failed":
        return 409, {"status": "payment_failed", "error": "订单支付已失败，请重新下单"}

    status, payment_status, paid = simulate_payment()
    now = _now()
    payment = {
        "payment_id": "PAY-" + uuid.uuid4().hex[:12].upper(),
        "order_id": order_id,
        "amount_cents": order["total_cents"],
        "method": method,
        "status": "success" if paid else payment_status,
        "message": "" if paid else FAULT_TEXT.get(STATE["fault"], "支付未完成，订单未生效"),
        "created_at": now,
    }
    payment_insert(payment)

    if paid:
        order_update(order_id, status="paid", payment_status="paid", payment_method=method,
                     paid_at=now, updated_at=now)
        if not order["is_probe"]:
            call_service(CARTS_URL, "DELETE", "/api/cart",
                         headers={"Cookie": f"{COOKIE_NAME}={sid}"})
        return 200, {"status": "ok", "order": _with_payments(order_get(order_id, sid) or order),
                     "payment": payment, "payment_status": "paid",
                     "service": "ms-orders", "stock_held": True}

    if not order["stock_released"]:
        call_stock("release", order["items"])
    order_update(order_id, status="payment_failed", payment_status=payment_status,
                 payment_method=method, updated_at=now, stock_released=1)
    # 诊断取证：让 5xx 指标和容器日志都能看到业务失败原因
    print(f"shop payment failed order={order_id} reason={payment_status} "
          f"method={method} amount={order['total_cents']}", flush=True)
    updated = order_get(order_id, sid) or order
    return 504, {"status": "degraded", "order": _with_payments(updated), "payment": payment,
                 "payment_status": payment_status, "stock_held": False,
                 "error": payment["message"]}


def cancel_order(order_id: str, sid: str) -> tuple[int, dict[str, Any]]:
    order = order_get(order_id, sid)
    if not order:
        return 404, {"status": "not_found", "error": "订单不存在"}
    if order["status"] == "paid":
        return 409, {"status": "paid", "error": "订单已支付，不能取消"}
    if order["status"] != "cancelled":
        if not order["stock_released"]:
            call_stock("release", order["items"])
        order_update(order_id, status="cancelled", payment_status="cancelled",
                     updated_at=_now(), stock_released=1)
    return 200, {"status": "cancelled", "order": _with_payments(order_get(order_id, sid) or order)}


def checkout(sid: str, idem_key: str, is_probe: bool = False,
             items_override: dict[str, int] | None = None) -> tuple[int, dict[str, Any]]:
    """兼容旧调用：创建待支付订单 + 立即用余额支付（探针 / loadgen 使用）。"""
    code, draft = create_draft(sid, idem_key, is_probe=is_probe, items_override=items_override)
    if code != 200:
        return code, draft
    order = draft.get("order") or {}
    if draft.get("idempotent") and order.get("status") == "paid":
        return 200, {"status": "ok", "order": order, "payment_status": "paid",
                     "service": "ms-orders", "stock_held": True}
    if order.get("status") != "pending_payment":
        return 200, {"status": "degraded", "order": order,
                     "payment_status": order.get("payment_status", ""), "stock_held": False}
    code, result = pay_order(order["order_id"], sid, "balance")
    result.setdefault("payment_status", (result.get("order") or {}).get("payment_status", ""))
    return code, result


def call_stock(action: str, payload: Any) -> tuple[bool, list[dict[str, Any]], str]:
    """库存预留 / 回滚。本机是 catalogue 时直接走 SQLite，否则 HTTP 调用。"""
    if ROLE == "ms-catalogue":
        return stock_reserve(payload) if action == "reserve" else (True, [], "")
    if action == "reserve":
        code, data = call_service(CATALOGUE_URL, "POST", "/internal/stock/reserve", payload)
        return code == 200 and data.get("ok") is True, data.get("items") or [], data.get("error", "")
    call_service(CATALOGUE_URL, "POST", "/internal/stock/release", {"items": payload})
    return True, [], ""


# --------------------------------------------------------------------------
# 业务探针：真实加购 → 结算 → 支付 → 清理，不污染真实订单
# --------------------------------------------------------------------------
def shop_probe() -> dict[str, Any]:
    sid = PROBE_GUEST + uuid.uuid4().hex[:10]
    cookie = f"{COOKIE_NAME}={sid}"
    code, added = call_service(
        CARTS_URL, "POST", "/api/cart/items", {"sku": PROBE_SKU, "quantity": 1},
        headers={"Cookie": cookie},
    )
    if code != 200:
        return {"service": "ms-orders", "status": "degraded",
                "error": "购物车不可用，下单链路未通过", "order_id": ""}
    result: dict[str, Any] = {}
    try:
        status, result = checkout(sid, "probe-" + uuid.uuid4().hex, is_probe=True)
        order = result.get("order") or {}
        payload = {
            "service": "ms-orders",
            "status": "ok" if status == 200 and result.get("payment_status") == "paid" else "degraded",
            "payment_status": result.get("payment_status") or order.get("payment_status") or "pending",
            "order_id": order.get("order_id", ""),
            "order_status": order.get("status", ""),
        }
        if result.get("error"):
            payload["error"] = result["error"]
        return payload
    finally:
        order = result.get("order") or {}
        if order.get("order_id"):
            order_remove(order["order_id"])
        # 只回滚「确实还占着」的库存；支付失败时 checkout 已回滚过，不能重复加回
        if result.get("stock_held"):
            call_service(CATALOGUE_URL, "POST", "/internal/stock/release",
                         {"items": [{"sku": PROBE_SKU, "quantity": 1}]})
        call_service(CARTS_URL, "DELETE", "/api/cart", headers={"Cookie": cookie})


# --------------------------------------------------------------------------
# 请求分派：返回 (HTTP 状态码, JSON 对象, 额外响应头)
# --------------------------------------------------------------------------
def _sid(headers: dict[str, str]) -> tuple[str, dict[str, str]]:
    raw = headers.get("Cookie", "")
    for part in raw.split(";"):
        key, _, value = part.strip().partition("=")
        if key == COOKIE_NAME and value:
            return value, {}
    sid = "g-" + uuid.uuid4().hex[:12]
    return sid, {"Set-Cookie": f"{COOKIE_NAME}={sid}; Path=/; Max-Age={CART_TTL}; SameSite=Lax"}


def _fault_from_query(query: str) -> tuple[str, dict]:
    qs = parse_qs(query)
    mode = qs.get("mode", [""])[0]
    on = qs.get("on", ["1"])[0] in ("1", "true", "on")
    if mode not in FAULT_MODES:
        return "", {"error": "不支持的故障模式"}
    STATE["fault"] = mode if on else ""
    return "", {"fault": STATE["fault"], "hint": "故障开关只在进程内存，重启容器即清除"}


def dispatch(role: str, method: str, path: str, query: str,
             headers: dict[str, str], body: dict | None = None) -> tuple[int, dict, dict]:
    """所有新业务路由的入口；/work 不经过这里。"""
    parsed = urlparse(path)
    route = parsed.path.rstrip("/") or "/"
    sid, extra = _sid(headers)

    # ---- 故障控制面（所有角色都可用，各进程独立） ----
    if route == "/admin/shop-fault":
        return 200, _fault_from_query(query)[1], extra
    if route == "/admin/shop-reset":
        qs = parse_qs(query)
        if qs.get("confirm", ["0"])[0] not in ("1", "true", "on"):
            return 400, {"error": "重置需要 confirm=1"}, extra
        reset_data()
        return 200, {"reset": True}, extra

    # ---- 商品目录 ----
    if role == "ms-catalogue":
        if route == "/api/products" and method == "GET":
            return 200, {"products": [p for p in products() if p["sku"] != PROBE_SKU]}, extra
        if route.startswith("/api/products/") and method == "GET":
            item = product(route.rsplit("/", 1)[-1])
            return (200, {"product": item}, extra) if item else (404, {"error": "商品不存在"}, extra)
        if route == "/internal/stock/reserve" and method == "POST":
            ok, snapshot, reason = stock_reserve(body or {})
            return (200, {"ok": True, "items": snapshot}, extra) if ok else (
                409, {"ok": False, "error": reason}, extra)
        if route == "/internal/stock/release" and method == "POST":
            stock_release((body or {}).get("items") or [])
            return 200, {"ok": True}, extra

    # ---- 购物车 ----
    if role == "ms-carts":
        if STATE["fault"] == "carts_latency":
            time.sleep(2.0)
        if route == "/api/cart" and method == "GET":
            return 200, {"items": cart_get(sid), "guest_id": sid}, extra
        if route == "/api/cart" and method == "DELETE":
            cart_set(sid, {})
            return 200, {"items": {}}, extra
        if route == "/api/cart/items" and method == "POST":
            sku = str((body or {}).get("sku", ""))
            qty = int((body or {}).get("quantity", 1))
            if not sku or qty < 1:
                return 400, {"error": "商品或数量不正确"}, extra
            items = cart_get(sid)
            items[sku] = items.get(sku, 0) + qty
            cart_set(sid, items)
            return 200, {"items": items}, extra
        if route.startswith("/api/cart/items/"):
            sku = route.rsplit("/", 1)[-1]
            items = cart_get(sid)
            if method == "PATCH":
                qty = int((body or {}).get("quantity", 0))
                if qty < 1:
                    return 400, {"error": "数量不正确"}, extra
                items[sku] = qty
            elif method == "DELETE":
                items.pop(sku, None)
            else:
                return 405, {"error": "不支持的方法"}, extra
            cart_set(sid, items)
            return 200, {"items": items}, extra

    # ---- 订单 ----
    if role == "ms-orders":
        if route == "/shop/probe" and method == "GET":
            extra["Cache-Control"] = "no-store"
            return 200, shop_probe(), extra
        if route == "/api/orders" and method == "GET":
            raw_limit = parse_qs(query).get("limit", ["20"])[0]
            return 200, {"orders": list_orders(sid, int(raw_limit) if raw_limit.isdigit() else 20)}, extra
        if route == "/api/orders" and method == "POST":
            key = headers.get("Idempotency-Key") or ("auto-" + uuid.uuid4().hex)
            return (*checkout(sid, key), extra)
        if route == "/api/orders/draft" and method == "POST":
            key = headers.get("Idempotency-Key") or ("draft-" + uuid.uuid4().hex)
            return (*create_draft(sid, key), extra)
        if route.startswith("/api/orders/") and route.endswith("/pay") and method == "POST":
            order_id = route.split("/")[-2]
            method_name = str((body or {}).get("method") or "balance")
            return (*pay_order(order_id, sid, method_name), extra)
        if route.startswith("/api/orders/") and route.endswith("/cancel") and method == "POST":
            order_id = route.split("/")[-2]
            return (*cancel_order(order_id, sid), extra)
        if route.startswith("/api/orders/") and method == "GET":
            order = order_get(route.rsplit("/", 1)[-1], sid)
            return (200, {"order": _with_payments(order)}, extra) if order else (
                404, {"error": "订单不存在"}, extra)

    # ---- 前端代理 ----
    if role == "ms-frontend" and route.startswith("/api/"):
        if route.startswith("/api/products") or route.startswith("/internal/"):
            base, target = CATALOGUE_URL, route
        elif route.startswith("/api/cart"):
            base, target = CARTS_URL, route
        else:
            base, target = ORDERS_URL, route
        fwd = {"Cookie": f"{COOKIE_NAME}={sid}"}
        if headers.get("Idempotency-Key"):
            fwd["Idempotency-Key"] = headers["Idempotency-Key"]
        code, data = call_service(base, method, target, body, headers=fwd)
        return code, data, extra
    if role == "ms-frontend" and route == "/shop/probe" and method == "GET":
        code, data = call_service(ORDERS_URL, "GET", "/shop/probe")
        extra["Cache-Control"] = "no-store"
        return code, data, extra

    return 404, {"error": "接口不存在"}, extra
