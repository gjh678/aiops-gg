#!/usr/bin/env bash
# 渲染并启动监控栈。
#
# Alertmanager 的配置文件不支持环境变量替换，所以这里用模板 + sed 生成真实配置。
# 真实配置（含平台访问 Token）只落在服务器上，不进 Git。
set -euo pipefail

cd "$(dirname "$0")"

if [[ -z "${AIOPS_ACCESS_TOKEN:-}" ]]; then
  echo "缺少 AIOPS_ACCESS_TOKEN。" >&2
  echo "用法：AIOPS_ACCESS_TOKEN='<平台访问 Token>' ./install.sh" >&2
  exit 1
fi

umask 077
sed "s|__AIOPS_ACCESS_TOKEN__|${AIOPS_ACCESS_TOKEN}|g" \
  alertmanager.yml.tmpl > alertmanager.yml
chmod 600 alertmanager.yml

docker compose -f docker-compose.yml up -d
echo "监控栈已启动。真实配置：$(pwd)/alertmanager.yml（已 gitignore）"
