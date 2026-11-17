#!/usr/bin/env bash
# AIOps 原生一键部署：venv + systemd
#
# 用法（在项目根目录执行）：
#   bash scripts/install_native_one_click.sh
#   bash scripts/install_native_one_click.sh --port 8000
#   bash scripts/install_native_one_click.sh --env dev --skip-systemd
#
# 说明：
# - 不覆盖已有 .env；缺 ACCESS_TOKEN 时自动生成；
# - 不在脚本里写死 LLM Key，部署后需要在 .env 里填；
# - 默认安装 systemd 服务 aiops-platform；
# - 不会修改防火墙、Nginx、监控系统。
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PORT="${PORT:-8000}"
APP_ENV="${APP_ENV:-prod}"
RUN_USER="${RUN_USER:-$(id -un)}"
ENV_FILE="${ENV_FILE:-$ROOT/.env}"
SKIP_SYSTEMD="${SKIP_SYSTEMD:-0}"

usage() {
  cat <<'EOF'
AIOps 原生一键部署

用法：
  bash scripts/install_native_one_click.sh [选项]

选项：
  --port <端口>       应用端口，默认 8000
  --env <环境>        dev/test/prod，默认 prod
  --env-file <路径>   指定 .env，默认项目根目录 .env
  --skip-systemd      只安装依赖，不安装 systemd
  --help              显示帮助

示例：
  bash scripts/install_native_one_click.sh
  bash scripts/install_native_one_click.sh --port 8010 --env dev
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --port)
      [[ $# -ge 2 ]] || { echo "缺少 --port 参数值" >&2; exit 2; }
      PORT="$2"; shift 2 ;;
    --env)
      [[ $# -ge 2 ]] || { echo "缺少 --env 参数值" >&2; exit 2; }
      APP_ENV="$2"; shift 2 ;;
    --env-file)
      [[ $# -ge 2 ]] || { echo "缺少 --env-file 参数值" >&2; exit 2; }
      ENV_FILE="$2"; shift 2 ;;
    --skip-systemd)
      SKIP_SYSTEMD=1; shift ;;
    --help|-h)
      usage; exit 0 ;;
    *)
      echo "未知参数：$1" >&2
      usage
      exit 2 ;;
  esac
done

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "缺少命令：$1" >&2
    return 1
  }
}

ensure_env_value() {
  local key="$1"
  local value="$2"
  if grep -q "^${key}=" "$ENV_FILE"; then
    sed -i "s#^${key}=.*#${key}=${value}#" "$ENV_FILE"
  else
    printf '\n%s=%s\n' "$key" "$value" >> "$ENV_FILE"
  fi
}

echo "== AIOps 原生一键部署 =="
echo "项目：$ROOT"
echo "环境：$APP_ENV"
echo "端口：$PORT"
echo "用户：$RUN_USER"
echo "配置文件：$ENV_FILE"

require_cmd python3 || {
  echo "请先安装 Python 3.10+，例如：sudo apt install -y python3 python3-venv python3-pip" >&2
  exit 2
}
require_cmd curl || {
  echo "请先安装 curl：sudo apt install -y curl" >&2
  exit 2
}

if [[ ! -f requirements.txt ]]; then
  echo "当前目录不像项目根目录：缺少 requirements.txt" >&2
  exit 2
fi

# ---------- 1. .env ----------
if [[ ! -f "$ENV_FILE" ]]; then
  if [[ -f .env.example ]]; then
    cp .env.example "$ENV_FILE"
    echo "已从 .env.example 创建 $ENV_FILE"
  else
    echo "缺少 .env 和 .env.example，无法继续" >&2
    exit 2
  fi
fi

chmod 600 "$ENV_FILE"

if ! grep -q '^ACCESS_TOKEN=.\+' "$ENV_FILE"; then
  TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
  ensure_env_value ACCESS_TOKEN "$TOKEN"
  echo "已生成新的 ACCESS_TOKEN；请从 $ENV_FILE 获取，不要外传"
else
  echo "检测到已有 ACCESS_TOKEN，保持不变"
fi

ensure_env_value ENV "$APP_ENV"
ensure_env_value HOST "127.0.0.1"

# 端口写在 .env 里，供非 systemd 启动时参考
ensure_env_value PORT "$PORT"

if ! grep -q '^LLM_API_KEY=.\+' "$ENV_FILE"; then
  echo "警告：LLM_API_KEY 为空。服务能启动，但真实三岗诊断会返回 503。" >&2
fi

# ---------- 2. venv ----------
echo "== 创建/复用虚拟环境 =="
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
  echo "已创建 .venv"
else
  echo "复用已有 .venv"
fi

# 防止用户全局 pip 配置把包装到 ~/.local
export PIP_USER=0
. .venv/bin/activate

echo "== 安装 Python 依赖 =="
python -m pip install -r requirements.txt

echo "== 校验应用导入 =="
python - <<'PY'
from app.main import app
print("app import ok:", app.title)
PY

# ---------- 3. systemd ----------
if [[ "$SKIP_SYSTEMD" == "1" ]]; then
  echo "== 已跳过 systemd；可手动启动 =="
  echo "cd $ROOT && . .venv/bin/activate && uvicorn app.main:app --host 127.0.0.1 --port $PORT"
  exit 0
fi

if ! command -v systemctl >/dev/null 2>&1; then
  echo "系统没有 systemd，无法安装托管服务；请用 --skip-systemd 或手动启动" >&2
  exit 2
fi

if [[ ! -f scripts/install_systemd.sh ]]; then
  echo "缺少 scripts/install_systemd.sh" >&2
  exit 2
fi

if [[ $EUID -eq 0 ]]; then
  SUDO=()
else
  if ! command -v sudo >/dev/null 2>&1; then
    echo "需要 root 安装 systemd，但当前不是 root 且没有 sudo" >&2
    exit 2
  fi
  SUDO=(sudo)
fi

echo "== 安装 systemd 服务 =="
"${SUDO[@]}" env \
  APP_DIR="$ROOT" \
  RUN_USER="$RUN_USER" \
  PORT="$PORT" \
  bash scripts/install_systemd.sh

# ---------- 4. 健康检查 ----------
echo "== 等待 /health =="
HEALTH_URL="http://127.0.0.1:${PORT}/health"
for i in $(seq 1 30); do
  if curl -fsS --max-time 3 "$HEALTH_URL" >/tmp/aiops-health.json 2>/dev/null; then
    echo "健康检查通过：$HEALTH_URL"
    cat /tmp/aiops-health.json
    echo
    echo "部署完成。"
    echo "下一步："
    echo "1) 在 $ENV_FILE 填写 LLM_API_KEY（如尚未填写）"
    echo "2) 打开工作台：http://127.0.0.1:${PORT}/"
    echo "3) 查看服务日志：journalctl -u aiops-platform -f"
    exit 0
  fi
  sleep 2
done

echo "健康检查超时：$HEALTH_URL" >&2
echo "查看日志：journalctl -u aiops-platform --no-pager -n 80" >&2
exit 1
