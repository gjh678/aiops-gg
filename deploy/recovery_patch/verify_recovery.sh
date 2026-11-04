#!/usr/bin/env bash
# 部署后自检：探针接口是否可用、服务是否活着。
# 用法：bash deploy/recovery_patch/verify_recovery.sh [项目根目录]
set -euo pipefail

ROOT="${1:-/root/aiops}"
BASE="http://127.0.0.1:8000"
TOKEN="$(grep -E '^ACCESS_TOKEN=' "$ROOT/.env" 2>/dev/null | cut -d= -f2- | tr -d '"' || true)"

if [ -z "${TOKEN}" ]; then
  echo "× 没从 $ROOT/.env 读到 ACCESS_TOKEN，后续请求会 401"
fi

echo "== 1. 服务状态 =="
systemctl is-active aiops-platform || true

echo
echo "== 2. /health =="
curl -sS -o /dev/null -w "HTTP %{http_code}\n" "${BASE}/health"

echo
echo "== 3. 探针覆盖 =="
curl -sS -H "X-Access-Token: ${TOKEN}" "${BASE}/api/recovery/probes" \
  | python3 -c 'import sys,json; d=json.load(sys.stdin); print("count =", d["count"]); [print(" -", p["alertname"]) for p in d["probes"][:5]]; print(" ...")'

echo
echo "== 4. 单次恢复检查（CpuUsageHigh，最多 20 秒）=="
curl -sS -H "X-Access-Token: ${TOKEN}" -H "Content-Type: application/json" \
  -X POST "${BASE}/api/recovery/check" \
  -d '{"alertname":"CpuUsageHigh","max_wait_s":20,"interval_s":5}' \
  | python3 -m json.tool

echo
echo "== 5. 最近错误日志 =="
journalctl -u aiops-platform -n 20 --no-pager | tail -10 || true
