#!/usr/bin/env bash
# AIOps 本地实验环境故障注入工具（P4）
# 所有命令均需人工在 VM 内执行；AIOps 内核不持有执行权。
set -euo pipefail

usage() {
  cat <<'EOF'
用法: chaos.sh <场景>
场景:
  carts-stop       停止 carts 服务（重启策略 unless-stopped 不生效，需手动恢复）
  carts-restart    恢复 carts 服务
  carts-db-stop    停止 carts-db 数据库
  carts-db-restart 恢复 carts-db
  front-cpu        给 front-end 容器加 CPU 压力（默认 2 核，60 秒）
  front-netem      给 front-end 出口加 300ms 延迟（需容器内 tc）
  status           查看关键容器状态
EOF
}

case "${1:-}" in
  carts-stop)        docker stop carts ;;
  carts-restart)     docker start carts ;;
  carts-db-stop)     docker stop carts-db ;;
  carts-db-restart)  docker start carts-db ;;
  front-cpu)
    duration="${2:-60}"
    cpus="${3:-2}"
    docker exec -d front-end sh -c "dd if=/dev/zero of=/dev/null &" || true
    echo "提示：front-end 镜像无 stress 工具，请用 docker update --cpus 0.5 front-end 模拟资源不足"
    ;;
  front-netem)
    docker exec front-end tc qdisc add dev eth0 root netem delay 300ms || echo "镜像内无 tc，改用 pause 容器验证"
    ;;
  status)
    docker ps --filter name=carts --filter name=front-end --format 'table {{.Names}}\t{{.Status}}'
    ;;
  *) usage; exit 1 ;;
esac
