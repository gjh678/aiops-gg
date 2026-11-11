#!/usr/bin/env bash
# 新服务器一键接入 AIOps：
#   1) 安装 node_exporter + systemd
#   2) 校验本地 /metrics
#   3) 凭平台生成的一次性 token 自注册
#
# 用法（在目标服务器上，root）：
#   sudo bash onboard_server.sh \
#     --platform http://47.99.2.222:8000 \
#     --register-token "<一次性token>" \
#     --asset-id host-new-01
#
# 可选：
#   --mgmt-ip 10.0.0.10        管理 IP（默认自动探测）
#   --exporter-target IP:9100  云端实际能抓到的地址（NAT/frp 场景必填）
#   --exporter-port 9100
#   --allow-from 47.99.2.222   仅允许平台 IP 访问 exporter（推荐）
#   --node-exporter-version 1.8.2
#   --dry-run                  只打印计划，不安装
set -euo pipefail

PLATFORM=""
REGISTER_TOKEN=""
ASSET_ID=""
MGMT_IP=""
EXPORTER_TARGET=""
EXPORTER_PORT="${EXPORTER_PORT:-9100}"
ALLOW_FROM=""
NODE_EXPORTER_VERSION="${NODE_EXPORTER_VERSION:-1.8.2}"
DRY_RUN="0"

usage() {
  sed -n '2,28p' "$0" | sed 's/^# \{0,1\}//'
}

need_value() {
  [[ $# -ge 2 && -n "${2:-}" ]] || { echo "缺少参数值：$1" >&2; exit 2; }
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --platform) need_value "$@"; PLATFORM="$2"; shift 2 ;;
    --register-token) need_value "$@"; REGISTER_TOKEN="$2"; shift 2 ;;
    --asset-id) need_value "$@"; ASSET_ID="$2"; shift 2 ;;
    --mgmt-ip) need_value "$@"; MGMT_IP="$2"; shift 2 ;;
    --exporter-target) need_value "$@"; EXPORTER_TARGET="$2"; shift 2 ;;
    --exporter-port) need_value "$@"; EXPORTER_PORT="$2"; shift 2 ;;
    --allow-from) need_value "$@"; ALLOW_FROM="$2"; shift 2 ;;
    --node-exporter-version) need_value "$@"; NODE_EXPORTER_VERSION="$2"; shift 2 ;;
    --dry-run) DRY_RUN="1"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage >&2; exit 2 ;;
  esac
done

[[ $EUID -eq 0 ]] || { echo "需要 root：sudo bash $0" >&2; exit 1; }
[[ -n "$PLATFORM" ]] || { echo "必须提供 --platform" >&2; exit 2; }
[[ -n "$REGISTER_TOKEN" ]] || { echo "必须提供 --register-token" >&2; exit 2; }
[[ -n "$ASSET_ID" ]] || { echo "必须提供 --asset-id" >&2; exit 2; }
[[ "$ASSET_ID" =~ ^[a-z0-9][a-z0-9-]{2,63}$ ]] || { echo "asset_id 不合法" >&2; exit 2; }
[[ "$EXPORTER_PORT" =~ ^[0-9]+$ ]] && (( EXPORTER_PORT >= 1 && EXPORTER_PORT <= 65535 )) || {
  echo "exporter-port 不合法" >&2; exit 2;
}
PLATFORM="${PLATFORM%/}"

if [[ -n "$ALLOW_FROM" ]] && ! [[ "$ALLOW_FROM" =~ ^[0-9.]+$ ]]; then
  echo "--allow-from 需要 IPv4 地址" >&2; exit 2
fi

if [[ -z "$MGMT_IP" ]]; then
  MGMT_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
fi
if [[ -z "$EXPORTER_TARGET" ]]; then
  EXPORTER_TARGET="${MGMT_IP}:${EXPORTER_PORT}"
fi

ARCH="amd64"
case "$(uname -m)" in
  x86_64|amd64) ARCH="amd64" ;;
  aarch64|arm64) ARCH="arm64" ;;
  armv7l) ARCH="armv7" ;;
  *) echo "不支持的架构：$(uname -m)" >&2; exit 1 ;;
esac

echo "=== AIOps 服务器接入 ==="
echo "平台       : $PLATFORM"
echo "asset_id   : $ASSET_ID"
echo "管理 IP    : $MGMT_IP"
echo "exporter   : $EXPORTER_TARGET"
echo "架构       : linux-$ARCH"
echo "node_exporter: $NODE_EXPORTER_VERSION"

if [[ "$DRY_RUN" == "1" ]]; then
  echo "[dry-run] 不下载、不安装、不注册"
  exit 0
fi

WORKDIR="$(mktemp -d)"
trap 'rm -rf "$WORKDIR"' EXIT
ARCHIVE="$WORKDIR/node_exporter.tar.gz"
URL="https://github.com/prometheus/node_exporter/releases/download/v${NODE_EXPORTER_VERSION}/node_exporter-${NODE_EXPORTER_VERSION}.linux-${ARCH}.tar.gz"

echo "[1/4] 下载 node_exporter ..."
if ! curl -fsSL --retry 2 --max-time 60 "$URL" -o "$ARCHIVE"; then
  echo "下载失败：$URL" >&2
  echo "请检查服务器出网/代理，或手动把二进制放到 /usr/local/bin/node_exporter" >&2
  exit 1
fi
tar -xzf "$ARCHIVE" -C "$WORKDIR"
BIN="$WORKDIR/node_exporter-${NODE_EXPORTER_VERSION}.linux-${ARCH}/node_exporter"
[[ -x "$BIN" ]] || { echo "压缩包内未找到 node_exporter" >&2; exit 1; }

echo "[2/4] 安装并启动 systemd ..."
install -m 0755 "$BIN" /usr/local/bin/node_exporter
id node_exporter >/dev/null 2>&1 || useradd --no-create-home --shell /bin/false node_exporter
cat >/etc/systemd/system/node_exporter.service <<EOF
[Unit]
Description=Node Exporter
After=network-online.target

[Service]
User=node_exporter
Group=node_exporter
ExecStart=/usr/local/bin/node_exporter --web.listen-address=:${EXPORTER_PORT}
Restart=always

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now node_exporter
systemctl is-active --quiet node_exporter || {
  echo "node_exporter 启动失败，查看：journalctl -u node_exporter -n 50" >&2
  exit 1
}

echo "[3/4] 校验本地指标 ..."
for _ in 1 2 3 4 5; do
  if curl -fsS --max-time 3 "http://127.0.0.1:${EXPORTER_PORT}/metrics" >/dev/null 2>&1; then
    echo "本地 /metrics 正常"
    break
  fi
  sleep 1
done

if [[ -n "$ALLOW_FROM" ]]; then
  echo "配置防火墙，仅允许 $ALLOW_FROM 访问 ${EXPORTER_PORT}/tcp ..."
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
    ufw allow from "$ALLOW_FROM" to any port "$EXPORTER_PORT" proto tcp
  elif command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active --quiet firewalld; then
    firewall-cmd --permanent --add-rich-rule="rule family=ipv4 source address=${ALLOW_FROM} port port=${EXPORTER_PORT} protocol=tcp accept" >/dev/null
    firewall-cmd --reload >/dev/null
  else
    echo "未检测到活动的 ufw/firewalld；请手动放行 ${EXPORTER_PORT}/tcp"
  fi
fi

echo "[4/4] 注册到平台 ..."
# token 通过环境变量传给 python，避免出现在进程列表；curl 用 --config 传 header
export AIOPS_REGISTER_TOKEN="$REGISTER_TOKEN"
AIOPS_ASSET_ID="$ASSET_ID" \
AIOPS_MGMT_IP="$MGMT_IP" \
AIOPS_EXPORTER_TARGET="$EXPORTER_TARGET" \
AIOPS_NODE_EXPORTER_VERSION="$NODE_EXPORTER_VERSION" \
python3 - >"$WORKDIR/register.json" <<'PY'
import json
import os

print(json.dumps({
    "token": os.environ["AIOPS_REGISTER_TOKEN"],
    "asset_id": os.environ["AIOPS_ASSET_ID"],
    "mgmt_ip": os.environ["AIOPS_MGMT_IP"],
    "exporter_target": os.environ["AIOPS_EXPORTER_TARGET"],
    "node_exporter_version": os.environ["AIOPS_NODE_EXPORTER_VERSION"],
}, ensure_ascii=False))
PY

HTTP_CODE="$(curl -sS -o "$WORKDIR/response.json" -w '%{http_code}' \
  -X POST "${PLATFORM}/api/assets/register" \
  -H 'Content-Type: application/json' \
  --data-binary @"$WORKDIR/register.json")"
if [[ "$HTTP_CODE" != "200" ]]; then
  echo "注册失败，HTTP $HTTP_CODE" >&2
  cat "$WORKDIR/response.json" >&2 || true
  echo >&2
  exit 1
fi
cat "$WORKDIR/response.json"
echo
echo "完成。Prometheus 通常会在 30 秒内发现 ${EXPORTER_TARGET}。"
echo "在平台 /assets 页面刷新即可看到 $ASSET_ID。"
