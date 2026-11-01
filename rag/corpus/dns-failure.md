# DNS 解析失败

## 现象

- 应用报 `Name or service not known` / `Temporary failure in name resolution`
- 接口大面积超时，但连接数、CPU 都正常
- 同一服务有时能连上、有时连不上
- 容器内 `ping baidu.com` 失败，但 `ping 1.1.1.1` 通

## 为什么这一类很隐蔽

DNS 失败的表现和"网络不通"几乎一样，但排查方向完全不同：

- 网络不通：所有目标都连不上，包括 IP
- **DNS 失败：IP 直连正常，只有域名解析失败**

所以第一步永远是：**用 IP 直连测试一次**，能立刻区分。

## 常见原因

1. `/etc/resolv.conf` 被覆盖或指向不可用的 DNS
2. DNS 服务器本身故障或限流
3. 容器内的 DNS 配置错误（Docker 默认转发到宿主机）
4. 域名在 hosts 或 CoreDNS 里配置错误
5. 本地 DNS 缓存污染

## 排查步骤

1. `cat /etc/resolv.conf` 看配置的 DNS 地址
2. `nslookup <domain> <dns-ip>` 直接指定 DNS 测试
3. `dig +trace <domain>` 看解析链路断在哪一步
4. 容器内测试：`docker exec <c> cat /etc/resolv.conf`
5. 对比宿主机与容器的解析结果

## 处置建议

- 修 DNS 配置，指向可用的解析服务
- 关键依赖加 hosts 兜底（治标）
- 应用侧加解析失败重试和缓存
- 容器场景检查 Docker 的 dns 配置

## 验证方式

- 域名解析恢复正常
- 应用不再报解析错误
- 接口成功率恢复
