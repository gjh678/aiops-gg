# 模拟网络设备：一个只讲 SNMP 的小盒子（无 node-exporter）。
#
# 为什么单独造镜像而不是用现成的 snmpd 镜像：
# 1. 需要 iproute2 在容器内创建/关闭 dummy 网卡，才能真实制造"接口 down"故障；
# 2. 基础镜像走 ARG，国内环境可换成镜像站，仓库本身保持中立。
ARG BASE_IMAGE=alpine:3.20
FROM ${BASE_IMAGE}

RUN apk add --no-cache net-snmp iproute2 \
    && mkdir -p /etc/snmp

COPY snmpd.conf /etc/snmp/snmpd.conf
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 161/udp
ENTRYPOINT ["/entrypoint.sh"]
