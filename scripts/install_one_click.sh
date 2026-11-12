#!/usr/bin/env bash
# AIOps 单机一键启动：构建镜像、启动服务、等待 /health。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if ! command -v docker >/dev/null 2>&1; then
  echo "缺少 docker，请先安装 Docker Engine 和 Compose 插件" >&2
  exit 2
fi
if [ ! -f .env ]; then
  echo "缺少 .env；请先从 .env.example 复制并填写配置" >&2
  exit 2
fi

docker compose -f docker-compose.prod.yml up -d --build

for i in $(seq 1 30); do
  if python3 - <<'PY' >/dev/null 2>&1
import urllib.request
with urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=3) as r:
    assert r.status == 200
PY
  then
    echo "AIOps 已启动：http://127.0.0.1:8000/health"
    exit 0
  fi
  sleep 2
done

echo "启动超时，请查看：docker compose -f docker-compose.prod.yml logs --tail=100 agent" >&2
exit 1
