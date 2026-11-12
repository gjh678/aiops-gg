#!/usr/bin/env bash
# 安装每日 02:30 的状态备份 timer。
# 用法：sudo bash scripts/install_backup_timer.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
[[ $EUID -eq 0 ]] || { echo "需要 root：sudo bash $0" >&2; exit 1; }
[[ -f "$ROOT/scripts/backup_state.sh" ]] || { echo "缺少 backup_state.sh" >&2; exit 1; }

for name in aiops-backup.service aiops-backup.timer; do
  template="$ROOT/deploy/systemd/${name}.tmpl"
  [[ -f "$template" ]] || { echo "缺少模板：$template" >&2; exit 1; }
  sed "s#__APP_DIR__#${ROOT}#g" "$template" > "/etc/systemd/system/${name}"
  chmod 644 "/etc/systemd/system/${name}"
done

systemctl daemon-reload
systemctl enable --now aiops-backup.timer
systemctl --no-pager list-timers aiops-backup.timer || true
echo "安装完成；手动验证：systemctl start aiops-backup.service && journalctl -u aiops-backup -n 20"
