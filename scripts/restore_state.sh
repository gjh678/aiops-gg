#!/usr/bin/env bash
# 从 backup_state.sh 生成的快照恢复 AIOps 本地状态。
# 用法：bash scripts/restore_state.sh backups/aiops-state-YYYYmmdd-HHMMSS.tar.gz --yes
set -euo pipefail

ARCHIVE="${1:-}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -z "$ARCHIVE" ] || [ ! -f "$ARCHIVE" ]; then
  echo "用法：bash scripts/restore_state.sh <backup.tar.gz> --yes" >&2
  exit 2
fi
if [ "${2:-}" != "--yes" ]; then
  echo "恢复会覆盖 ops/alerts、tickets、ops/state、ops/assets；确认后追加 --yes" >&2
  exit 2
fi

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
tar -xzf "$ARCHIVE" -C "$TMP"

for path in ops/alerts tickets ops/state ops/assets; do
  if [ ! -e "$TMP/$path" ]; then
    echo "备份缺少目录：$path" >&2
    exit 3
  fi
done

# 恢复前先保留当前状态，避免误操作无法回退。
SAFE="$ROOT/backups/pre-restore-$(date +%Y%m%d-%H%M%S)"
mkdir -p "$SAFE"
tar -czf "$SAFE/current-state.tar.gz" -C "$ROOT" ops/alerts tickets ops/state ops/assets

cp -a "$TMP/ops/." "$ROOT/ops/"
mkdir -p "$ROOT/tickets"
cp -a "$TMP/tickets/." "$ROOT/tickets/"
echo "restored: $ARCHIVE"
echo "pre-restore: $SAFE/current-state.tar.gz"
echo "请重启服务：systemctl restart aiops-platform"
