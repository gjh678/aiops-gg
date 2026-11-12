#!/usr/bin/env bash
# 备份 AIOps 本地状态（不含 .env 和密钥）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="${1:-$ROOT/backups}"
STAMP="$(date +%Y%m%d-%H%M%S)"
mkdir -p "$DEST"

tar -czf "$DEST/aiops-state-$STAMP.tar.gz" \
  -C "$ROOT" \
  ops/alerts \
  ops/tickets \
  ops/state \
  ops/assets

echo "backup: $DEST/aiops-state-$STAMP.tar.gz"
