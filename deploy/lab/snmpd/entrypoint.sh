#!/bin/sh
# 模拟交换机启动脚本：先造出两块"业务口"，再拉起 snmpd。
#
# wan0/wan1 是 dummy 网卡：不开流量，但会出现在 ifTable 里，
# 于是 `docker exec net-snmpd ip link set wan0 down` 就能制造一次真实的
# "接口 down" 故障（ifOperStatus=2），而不是伪造指标。
set -e

for iface in wan0 wan1; do
  ip link show "$iface" >/dev/null 2>&1 || ip link add "$iface" type dummy || true
  ip link set "$iface" up || true
done
# 管理口地址：compose 已按静态 IP 分配到 eth0，这里只做兜底
ip addr show eth0 | grep -q "172.28.0.10" || ip addr add 172.28.0.10/24 dev eth0 || true

exec snmpd -f -Lo -C -c /etc/snmp/snmpd.conf
