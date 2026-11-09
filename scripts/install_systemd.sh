#!/usr/bin/env bash
# 把平台从"裸 uvicorn 进程"收编成 systemd 服务。
#
# 为什么必须做：答辩演示要重启 VM。裸进程重启即消失，
# 而 systemd 托管能保证开机自启 + 崩溃自动拉起，日志也统一到 journald/文件。
#
# 用法（在目标机上，仓库根目录执行）：
#   sudo bash scripts/install_systemd.sh            # 默认用当前目录、当前用户
#   sudo APP_DIR=/opt/aiops PORT=8000 bash scripts/install_systemd.sh
set -euo pipefail

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
RUN_USER="${RUN_USER:-$(stat -c '%U' "$APP_DIR")}"
PORT="${PORT:-8000}"
UNIT_NAME="aiops-platform"
UNIT_PATH="/etc/systemd/system/${UNIT_NAME}.service"
TMPL="${APP_DIR}/deploy/systemd/${UNIT_NAME}.service.tmpl"

[[ $EUID -eq 0 ]] || { echo "需要 root：sudo bash $0" >&2; exit 1; }
[[ -f "$TMPL" ]] || { echo "缺少模板：$TMPL" >&2; exit 1; }
[[ -x "${APP_DIR}/.venv/bin/uvicorn" ]] || { echo "缺少 venv：${APP_DIR}/.venv/bin/uvicorn" >&2; exit 1; }
[[ -f "${APP_DIR}/.env" ]] || { echo "缺少 .env：${APP_DIR}/.env（先从 .env.example 复制）" >&2; exit 1; }

mkdir -p "${APP_DIR}/logs"
chown "${RUN_USER}:${RUN_USER}" "${APP_DIR}/logs"

sed -e "s#__APP_DIR__#${APP_DIR}#g" \
    -e "s#__USER__#${RUN_USER}#g" \
    -e "s#__PORT__#${PORT}#g" \
    "$TMPL" > "$UNIT_PATH"
chmod 644 "$UNIT_PATH"

systemctl daemon-reload
systemctl enable --now "${UNIT_NAME}"

# 裸进程会抢 8000 端口，装完必须确认只有一个监听者
sleep 2
systemctl --no-pager --lines=5 status "${UNIT_NAME}" || true
echo "--- 监听检查 ---"
ss -ltnp | grep ":${PORT}" || echo "警告：${PORT} 未被监听"
