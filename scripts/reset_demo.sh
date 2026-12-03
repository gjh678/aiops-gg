#!/usr/bin/env bash
# 演示环境一键复位：清内存故障 + 重置库存/订单 + 连续 3 次购买探针验收。
# 只在自有实验环境使用；不执行任何平台审批/修复动作。
set -euo pipefail

ORDERS_URL="${AIOPS_SHOP_ORDERS_URL:-http://127.0.0.1:8084}"
CARTS_URL="${AIOPS_SHOP_CARTS_URL:-http://127.0.0.1:8082}"
CATALOGUE_URL="${AIOPS_SHOP_CATALOGUE_URL:-http://127.0.0.1:8083}"

echo "[1/4] 清 orders/carts 内存故障开关"
curl -fsS --max-time 8 "$ORDERS_URL/admin/shop-fault?mode=&on=0"; echo
curl -fsS --max-time 8 "$CARTS_URL/admin/shop-fault?mode=&on=0"; echo

echo "[2/4] 重置 orders/carts/catalogue"
curl -fsS --max-time 8 "$ORDERS_URL/admin/shop-reset?confirm=1"; echo
curl -fsS --max-time 8 "$CARTS_URL/admin/shop-reset?confirm=1"; echo
curl -fsS --max-time 8 "$CATALOGUE_URL/admin/shop-reset?confirm=1"; echo

echo "[3/4] 连续 3 次购买探针"
for i in 1 2 3; do
  body="$(curl -fsS --max-time 8 "$ORDERS_URL/shop/probe")"
  echo "$body"
  python3 - "$body" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
assert d.get("status") == "ok", d
assert d.get("payment_status") == "paid", d
assert d.get("order_id"), d
PY
  sleep 2
done

echo "[4/4] 演示环境复位完成：加购 → 下单 → 付款 → 订单查询均可用"
