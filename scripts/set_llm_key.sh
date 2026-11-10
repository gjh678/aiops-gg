#!/usr/bin/env bash
# 交互式更新 LLM_API_KEY（可选同时切换 provider/model）。
#
# 设计目标：
# - Key 只从 TTY 隐藏输入，不回显、不进 shell history、不作为命令行参数；
# - 自动备份 .env，权限收紧到 600；
# - 重启 systemd 服务并做健康检查；失败自动回滚 .env；
# - 默认路径按脚本位置推导，云端/VM 都能用。
#
# 用法：
#   sudo bash scripts/set_llm_key.sh
#   sudo bash scripts/set_llm_key.sh --provider qwen
#   sudo bash scripts/set_llm_key.sh --provider deepseek --model deepseek-chat
#   sudo bash scripts/set_llm_key.sh --show
#
# 注意：必须在交互式终端运行；ssh 时加 -t。
set -euo pipefail
umask 077

APP_DIR="${APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
ENV_FILE="${ENV_FILE:-${APP_DIR}/.env}"
SERVICE_NAME="${SERVICE_NAME:-aiops-platform}"
PORT="${PORT:-8000}"
STATE_FILE="${LLM_STATE_PATH:-${APP_DIR}/ops/state/llm_profile.json}"

PROVIDER=""
MODEL=""
BASE_URL=""
KEY_ENV=""
NO_RESTART=0
SHOW=0

usage() {
  cat <<'EOF'
用法：
  sudo bash scripts/set_llm_key.sh [选项]

选项：
  --provider <name>   同时切换 provider：deepseek / qwen / moonshot / openai / local
  --model <name>      同时切换模型名
  --base-url <url>    同时切换 OpenAI 兼容端点
  --key-env <name>    写入哪个环境变量（默认按 provider 推导，未指定 provider 时用 LLM_API_KEY）
  --env-file <path>   指定 .env 路径（默认 <repo>/.env）
  --service <name>    指定 systemd 服务名（默认 aiops-platform）
  --port <port>       健康检查端口（默认 8000）
  --no-restart        只改配置，不重启服务
  --show              只显示当前配置（不显示 Key），不修改
  -h, --help          显示帮助

示例：
  sudo bash scripts/set_llm_key.sh
  sudo bash scripts/set_llm_key.sh --provider qwen
  sudo bash scripts/set_llm_key.sh --provider deepseek
  sudo bash scripts/set_llm_key.sh --provider deepseek --model deepseek-chat
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --provider) PROVIDER="${2:?--provider 需要参数}"; shift 2 ;;
    --model) MODEL="${2:?--model 需要参数}"; shift 2 ;;
    --base-url) BASE_URL="${2:?--base-url 需要参数}"; shift 2 ;;
    --key-env) KEY_ENV="${2:?--key-env 需要参数}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file 需要参数}"; shift 2 ;;
    --service) SERVICE_NAME="${2:?--service 需要参数}"; shift 2 ;;
    --port) PORT="${2:?--port 需要参数}"; shift 2 ;;
    --no-restart) NO_RESTART=1; shift ;;
    --show) SHOW=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "未知参数：$1" >&2; usage; exit 2 ;;
  esac
done

ENV_FILE="$(readlink -f "$ENV_FILE" 2>/dev/null || printf '%s' "$ENV_FILE")"

[[ -f "$ENV_FILE" ]] || { echo "找不到配置文件：$ENV_FILE" >&2; exit 1; }
[[ -r "$ENV_FILE" && -w "$ENV_FILE" ]] || { echo "没有读写权限：$ENV_FILE（请用 sudo）" >&2; exit 1; }
command -v python3 >/dev/null 2>&1 || { echo "缺少 python3" >&2; exit 1; }

if [[ "$SHOW" -eq 1 ]]; then
  python3 - "$ENV_FILE" <<'PY'
import pathlib, re, sys

p = pathlib.Path(sys.argv[1])
text = p.read_text(encoding="utf-8")

def value(name: str) -> str:
    m = re.search(rf"^{name}=(.*)$", text, flags=re.M)
    if not m:
        return "(未设置)"
    v = m.group(1).strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v

key = value("LLM_API_KEY")
print(f"配置文件：{p}")
print(f"LLM_PROVIDER={value('LLM_PROVIDER')}")
print(f"LLM_MODEL={value('LLM_MODEL')}")
print(f"LLM_BASE_URL={value('LLM_BASE_URL')}")
for name in ("LLM_API_KEY", "QWEN_API_KEY", "DEEPSEEK_API_KEY", "MOONSHOT_API_KEY", "OPENAI_API_KEY"):
    v = value(name)
    print(f"{name}=" + ("***（已配置）" if v and v != "(未设置)" else "(未配置)"))
PY
  exit 0
fi

# 已知 provider 的默认端点/模型；只改 Key 时不会用到这些。
case "$PROVIDER" in
  "") ;;
  deepseek)
    [[ -n "$BASE_URL" ]] || BASE_URL="https://api.deepseek.com/v1"
    [[ -n "$MODEL" ]] || MODEL="deepseek-chat"
    ;;
  qwen)
    [[ -n "$BASE_URL" ]] || BASE_URL="https://dashscope.aliyuncs.com/compatible-mode/v1"
    [[ -n "$MODEL" ]] || MODEL="qwen-plus"
    ;;
  moonshot)
    [[ -n "$BASE_URL" ]] || BASE_URL="https://api.moonshot.cn/v1"
    [[ -n "$MODEL" ]] || MODEL="moonshot-v1-8k"
    ;;
  openai)
    [[ -n "$BASE_URL" ]] || BASE_URL="https://api.openai.com/v1"
    [[ -n "$MODEL" ]] || MODEL="gpt-4o-mini"
    ;;
  local)
    [[ -n "$BASE_URL" ]] || BASE_URL="http://127.0.0.1:11434/v1"
    [[ -n "$MODEL" ]] || MODEL="qwen2.5:7b"
    ;;
  *)
    echo "未知 provider：$PROVIDER" >&2
    echo "可选：deepseek / qwen / moonshot / openai / local" >&2
    exit 2
    ;;
esac

if [[ -z "$KEY_ENV" ]]; then
  DEFAULT_PROVIDER="$PROVIDER"
  if [[ -z "$DEFAULT_PROVIDER" ]]; then
    DEFAULT_PROVIDER="$(awk -F= '/^LLM_PROVIDER=/{print $2; exit}' "$ENV_FILE" | tr -d '"')"
  fi
  case "$DEFAULT_PROVIDER" in
    deepseek) KEY_ENV="DEEPSEEK_API_KEY" ;;
    qwen) KEY_ENV="QWEN_API_KEY" ;;
    moonshot) KEY_ENV="MOONSHOT_API_KEY" ;;
    openai) KEY_ENV="OPENAI_API_KEY" ;;
    local) KEY_ENV="LLM_API_KEY" ;;
    *) KEY_ENV="LLM_API_KEY" ;;
  esac
fi

case "$KEY_ENV" in
  LLM_API_KEY|QWEN_API_KEY|DEEPSEEK_API_KEY|MOONSHOT_API_KEY|OPENAI_API_KEY) ;;
  *) echo "不支持的 key 环境变量：$KEY_ENV" >&2; exit 2 ;;
esac

OWNER="$(stat -c '%u:%g' "$ENV_FILE")"
BACKUP="${ENV_FILE}.bak-$(date +%Y%m%d-%H%M%S)-$$"
cp -a "$ENV_FILE" "$BACKUP"
chmod 600 "$BACKUP"

echo "配置文件：$ENV_FILE"
echo "备份：$BACKUP"
if [[ -n "$PROVIDER" ]]; then
  echo "目标 provider：$PROVIDER"
  echo "目标模型：$MODEL"
  echo "目标端点：$BASE_URL"
fi
echo "写入变量：$KEY_ENV"
echo "请输入新的 API Key（输入不回显）。"

# Key 只在 Python 进程内停留；不通过命令行参数或环境变量传递。
NEW_PROVIDER="$PROVIDER" NEW_MODEL="$MODEL" NEW_BASE_URL="$BASE_URL" NEW_KEY_ENV="$KEY_ENV" \
python3 - "$ENV_FILE" <<'PY'
import getpass, json, os, pathlib, re, sys

p = pathlib.Path(sys.argv[1])
key = getpass.getpass("New LLM_API_KEY: ").strip()
if not key:
    raise SystemExit("Key 为空，已取消")
confirm = getpass.getpass("Confirm LLM_API_KEY: ").strip()
if key != confirm:
    raise SystemExit("两次输入不一致，已取消")

text = p.read_text(encoding="utf-8")

def set_value(name: str, value: str) -> None:
    global text
    line = f"{name}={json.dumps(value)}"
    pattern = re.compile(rf"^{re.escape(name)}=.*$", flags=re.M)
    if pattern.search(text):
        text = pattern.sub(lambda _m: line, text)
    else:
        if not text.endswith("\n"):
            text += "\n"
        text += line + "\n"

set_value(os.environ.get("NEW_KEY_ENV", "LLM_API_KEY"), key)

provider = os.environ.get("NEW_PROVIDER", "").strip()
model = os.environ.get("NEW_MODEL", "").strip()
base_url = os.environ.get("NEW_BASE_URL", "").strip()

if provider:
    set_value("LLM_PROVIDER", provider)
if base_url:
    set_value("LLM_BASE_URL", base_url)
if model:
    set_value("LLM_MODEL", model)

p.write_text(text, encoding="utf-8")
print(f"已更新 {os.environ.get('NEW_KEY_ENV', 'LLM_API_KEY')}（值未显示）")
if provider:
    print(f"已更新 provider={provider} model={model} base_url={base_url}")
PY

chmod 600 "$ENV_FILE"
chown "$OWNER" "$ENV_FILE"

# 通过命令行换 provider 时，清掉上次在页面上选择的 profile，
# 否则服务重启后会优先恢复旧 profile，导致 .env 的新 provider 不生效。
if [[ -n "$PROVIDER" && -f "$STATE_FILE" ]]; then
  STATE_BACKUP="${STATE_FILE}.bak-$(date +%Y%m%d-%H%M%S)-$$"
  cp -a "$STATE_FILE" "$STATE_BACKUP"
  chmod 600 "$STATE_BACKUP"
  rm -f "$STATE_FILE"
  echo "已清除页面模型选择状态：$STATE_FILE（备份：$STATE_BACKUP）"
fi

COUNT="$(grep -c "^${KEY_ENV}=" "$ENV_FILE" || true)"
if [[ "$COUNT" -ne 1 ]]; then
  echo "警告：.env 中 ${KEY_ENV} 行数为 $COUNT，请检查" >&2
fi

if [[ "$NO_RESTART" -eq 1 ]]; then
  echo "已跳过重启（--no-restart）。"
  exit 0
fi

if [[ $EUID -ne 0 ]]; then
  echo "需要 root 才能重启服务；请用 sudo，或加 --no-restart。" >&2
  exit 1
fi

if ! systemctl cat "$SERVICE_NAME" >/dev/null 2>&1; then
  echo "找不到 systemd 服务：$SERVICE_NAME" >&2
  echo "请用 --service 指定服务名，或加 --no-restart 后手动重启。" >&2
  exit 1
fi

echo "重启服务：$SERVICE_NAME"
if ! systemctl restart "$SERVICE_NAME"; then
  echo "重启命令失败，恢复备份：$BACKUP" >&2
  cp -a "$BACKUP" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  chown "$OWNER" "$ENV_FILE"
  systemctl restart "$SERVICE_NAME" || true
  exit 1
fi

sleep 2
if ! systemctl is-active --quiet "$SERVICE_NAME"; then
  echo "服务未处于 active，恢复备份：$BACKUP" >&2
  cp -a "$BACKUP" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  chown "$OWNER" "$ENV_FILE"
  systemctl restart "$SERVICE_NAME" || true
  systemctl --no-pager --lines=20 status "$SERVICE_NAME" || true
  exit 1
fi

echo "服务已启动。"
echo "--- /health ---"
curl -fsS --max-time 5 "http://127.0.0.1:${PORT}/health" || echo "健康检查失败"
echo
echo "--- /version ---"
curl -fsS --max-time 5 "http://127.0.0.1:${PORT}/version" || echo "版本检查失败"
echo
echo "完成。Key 未显示；如页面仍报 401/402，请检查 Key 是否有效、额度是否充足。"
