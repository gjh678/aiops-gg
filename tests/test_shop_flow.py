# -*- coding: utf-8 -*-
"""真实购物闭环：库存、幂等、支付三态、故障文案、探针清理。

shop.py 不在 app 包里（随微服务镜像挂载），这里按路径加载，只测纯逻辑，
不依赖 Docker / Redis / Prometheus。
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SHOP_PATH = ROOT / "deploy" / "microservices" / "app" / "shop.py"


def _load_shop():
    spec = importlib.util.spec_from_file_location("shop_under_test", SHOP_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class FakeRedis:
    def __init__(self):
        self.data: dict[str, str] = {}

    def __call__(self, *parts):
        cmd = str(parts[0]).upper()
        if cmd == "SET":
            self.data[parts[1]] = parts[2]
            return "OK"
        if cmd == "GET":
            return self.data.get(parts[1])
        if cmd == "DEL":
            return 1 if self.data.pop(parts[1], None) is not None else 0
        raise AssertionError(f"unexpected redis command: {parts}")


@pytest.fixture()
def shop(tmp_path, monkeypatch):
    module = _load_shop()
    module.DATA_DIR = str(tmp_path)
    module.CATALOGUE_DB = str(tmp_path / "catalogue.db")
    module.ORDERS_DB = str(tmp_path / "orders.db")
    module.STATE["fault"] = ""

    redis = FakeRedis()
    monkeypatch.setattr(module, "_redis_cmd", redis)

    module.ROLE = "ms-catalogue"
    module.ensure_schema()
    module.ROLE = "ms-orders"
    module.ensure_schema()
    return module


@pytest.fixture()
def cart_state():
    return {}


@pytest.fixture()
def fake_backend(shop, cart_state, monkeypatch):
    def fake_call(base, method, path, payload=None, headers=None, timeout=3.0):
        payload = payload or {}
        if base == shop.CATALOGUE_URL and path == "/internal/stock/reserve":
            ok, snapshot, reason = shop.stock_reserve(payload)
            if ok:
                return 200, {"ok": True, "items": snapshot}
            return 409, {"ok": False, "error": reason}
        if base == shop.CATALOGUE_URL and path == "/internal/stock/release":
            shop.stock_release(payload.get("items") or [])
            return 200, {"ok": True}
        if base == shop.CARTS_URL and path == "/api/cart" and method == "GET":
            return 200, {"items": dict(cart_state)}
        if base == shop.CARTS_URL and path == "/api/cart" and method == "DELETE":
            cart_state.clear()
            return 200, {"items": {}}
        if base == shop.CARTS_URL and path == "/api/cart/items" and method == "POST":
            sku = payload.get("sku")
            cart_state[sku] = cart_state.get(sku, 0) + int(payload.get("quantity", 1))
            return 200, {"items": dict(cart_state)}
        return 404, {"error": "not found"}

    monkeypatch.setattr(shop, "call_service", fake_call)
    return fake_call


def _stock(shop, sku: str) -> int:
    return int(shop.product(sku)["stock"])


def test_catalogue_products_hide_probe_sku(shop):
    shop.ROLE = "ms-catalogue"
    code, payload, _ = shop.dispatch("ms-catalogue", "GET", "/api/products", "", {}, None)
    assert code == 200
    skus = {item["sku"] for item in payload["products"]}
    assert "SKU-1001" in skus
    assert shop.PROBE_SKU not in skus


def test_stock_reserve_is_atomic_and_releasable(shop):
    before = _stock(shop, "SKU-1002")
    ok, snapshot, reason = shop.stock_reserve({"SKU-1002": before + 1})
    assert ok is False and "库存不足" in reason
    assert _stock(shop, "SKU-1002") == before

    ok, snapshot, _ = shop.stock_reserve({"SKU-1002": 2})
    assert ok is True
    assert _stock(shop, "SKU-1002") == before - 2
    shop.stock_release(snapshot)
    assert _stock(shop, "SKU-1002") == before


def test_cart_add_update_delete(shop):
    shop.ROLE = "ms-carts"
    headers = {"Cookie": "shop_sid=g-test"}
    code, payload, _ = shop.dispatch("ms-carts", "POST", "/api/cart/items", "",
                                     headers, {"sku": "SKU-1001", "quantity": 2})
    assert code == 200 and payload["items"]["SKU-1001"] == 2
    code, payload, _ = shop.dispatch("ms-carts", "PATCH", "/api/cart/items/SKU-1001", "",
                                     headers, {"quantity": 3})
    assert payload["items"]["SKU-1001"] == 3
    code, payload, _ = shop.dispatch("ms-carts", "DELETE", "/api/cart/items/SKU-1001", "",
                                     headers, None)
    assert payload["items"] == {}


def test_checkout_success_and_idempotency(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    cart_state["SKU-1003"] = 1
    before = _stock(shop, "SKU-1003")

    code, first = shop.checkout("g-1", "idem-1")
    assert code == 200
    assert first["status"] == "ok"
    assert first["order"]["payment_status"] == "paid"
    assert _stock(shop, "SKU-1003") == before - 1

    code, second = shop.checkout("g-1", "idem-1")
    assert second["order"]["order_id"] == first["order"]["order_id"]
    assert _stock(shop, "SKU-1003") == before - 1


def test_payment_timeout_rolls_back_stock(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    shop.STATE["fault"] = "payment_timeout"
    cart_state["SKU-1001"] = 1
    before = _stock(shop, "SKU-1001")

    code, result = shop.checkout("g-2", "idem-2")
    assert code == 504
    assert result["status"] == "degraded"
    assert result["order"]["payment_status"] == "timeout"
    assert result["order"]["status"] == "payment_failed"
    assert _stock(shop, "SKU-1001") == before


def test_payment_declined_rolls_back_stock(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    shop.STATE["fault"] = "payment_declined"
    cart_state["SKU-1004"] = 1
    before = _stock(shop, "SKU-1004")

    code, result = shop.checkout("g-3", "idem-3")
    assert result["order"]["payment_status"] == "declined"
    assert _stock(shop, "SKU-1004") == before


def test_order_500_uses_real_business_text(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    shop.STATE["fault"] = "order_500"
    cart_state["SKU-1001"] = 1

    code, result = shop.checkout("g-4", "idem-4")
    assert code == 500
    text = json.dumps(result, ensure_ascii=False)
    assert "订单服务暂时不可用" in text
    assert "injected" not in text.lower()


def test_stock_conflict_keeps_stock(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    shop.STATE["fault"] = "stock_conflict"
    cart_state["SKU-1002"] = 1
    before = _stock(shop, "SKU-1002")

    code, result = shop.checkout("g-5", "idem-5")
    assert code == 409
    assert "库存不足" in result["error"]
    assert _stock(shop, "SKU-1002") == before


def test_probe_cleans_order_and_restores_stock(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    before = _stock(shop, shop.PROBE_SKU)

    payload = shop.shop_probe()
    assert payload["status"] == "ok"
    assert payload["payment_status"] == "paid"
    assert payload["order_id"]
    assert payload["order_id"] not in {
        row["order_id"] for row in shop_orders(shop)
    }
    assert shop.payments_for(payload["order_id"]) == []
    assert _stock(shop, shop.PROBE_SKU) == before
    assert cart_state == {}


def shop_orders(shop):
    with shop._connect(shop.ORDERS_DB) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM orders").fetchall()]


def test_draft_then_pay_success(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    cart_state["SKU-1003"] = 1
    before = _stock(shop, "SKU-1003")

    code, draft = shop.create_draft("g-10", "draft-10")
    assert code == 200 and draft["status"] == "pending_payment"
    assert draft["order"]["payment_status"] == "pending"
    assert _stock(shop, "SKU-1003") == before - 1

    code, paid = shop.pay_order(draft["order"]["order_id"], "g-10", "card")
    assert code == 200 and paid["status"] == "ok"
    assert paid["order"]["status"] == "paid"
    assert paid["order"]["payment_method"] == "card"
    assert paid["order"]["paid_at"]
    assert len(paid["order"]["payments"]) == 1
    assert paid["order"]["payments"][0]["status"] == "success"


def test_pay_timeout_rolls_back_and_keeps_payment_record(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    shop.STATE["fault"] = "payment_timeout"
    cart_state["SKU-1001"] = 1
    before = _stock(shop, "SKU-1001")

    code, draft = shop.create_draft("g-11", "draft-11")
    code, result = shop.pay_order(draft["order"]["order_id"], "g-11", "balance")
    assert code == 504
    assert result["status"] == "degraded"
    assert result["order"]["status"] == "payment_failed"
    assert result["order"]["payments"][-1]["status"] == "timeout"
    assert _stock(shop, "SKU-1001") == before


def test_cancel_draft_restores_stock(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    cart_state["SKU-1002"] = 1
    before = _stock(shop, "SKU-1002")

    code, draft = shop.create_draft("g-12", "draft-12")
    code, result = shop.cancel_order(draft["order"]["order_id"], "g-12")
    assert result["order"]["status"] == "cancelled"
    assert _stock(shop, "SKU-1002") == before


def test_order_list_only_returns_current_guest(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    cart_state["SKU-1003"] = 1
    shop.checkout("g-a", "list-a")
    cart_state["SKU-1003"] = 1
    shop.checkout("g-b", "list-b")

    assert len(shop.list_orders("g-a")) == 1
    assert shop.list_orders("g-a")[0]["guest_id"] == "g-a"
    assert len(shop.list_orders("g-b")) == 1


def test_pay_is_idempotent(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    cart_state["SKU-1003"] = 1
    code, draft = shop.create_draft("g-13", "draft-13")
    order_id = draft["order"]["order_id"]

    shop.pay_order(order_id, "g-13", "balance")
    code, again = shop.pay_order(order_id, "g-13", "balance")
    assert again["idempotent"] is True
    assert len(again["order"]["payments"]) == 1


def test_probe_reports_degraded_without_leaking_fault(shop, cart_state, fake_backend):
    shop.ROLE = "ms-orders"
    shop.STATE["fault"] = "payment_timeout"

    payload = shop.shop_probe()
    assert payload["status"] == "degraded"
    assert payload["payment_status"] == "timeout"
    assert "injected" not in json.dumps(payload, ensure_ascii=False).lower()


def test_frontend_proxies_api(shop, monkeypatch):
    shop.ROLE = "ms-frontend"
    seen = {}

    def fake_call(base, method, path, payload=None, headers=None, timeout=3.0):
        seen.update({"base": base, "method": method, "path": path})
        return 200, {"ok": True}

    monkeypatch.setattr(shop, "call_service", fake_call)
    code, payload, _ = shop.dispatch("ms-frontend", "GET", "/api/products", "",
                                     {"Cookie": "shop_sid=g-9"}, None)
    assert code == 200 and payload["ok"] is True
    assert seen["base"] == shop.CATALOGUE_URL


def test_business_probe_config_matches_shop_probe_response():
    """ops/probes/business.json 的断言必须和 /shop/probe 实际返回对齐。"""
    from app.business_probe import evaluate_payload, load_business_probes

    probes = load_business_probes(ROOT / "ops" / "probes" / "business.json")
    probe = probes["OrderBusinessDown"]
    healthy = {
        "service": "ms-orders", "status": "ok", "payment_status": "paid",
        "order_id": "ORD-TEST", "order_status": "paid",
    }
    ok, checks, reason = evaluate_payload(healthy, probe)
    assert ok, reason
    assert all(item["ok"] for item in checks)

    degraded = {**healthy, "status": "degraded", "payment_status": "timeout"}
    ok, _, _ = evaluate_payload(degraded, probe)
    assert ok is False


def test_work_endpoint_is_not_rewritten():
    """硬约束：/work 回归入口必须原样保留。"""
    source = (ROOT / "deploy" / "microservices" / "app" / "server.py").read_text(encoding="utf-8")
    assert 'parsed.path in {"/", "/work"}' in source
    assert "def _handle_work" in source
