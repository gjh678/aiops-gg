# 镜像拉取失败

## 现象

- 容器起不来，状态显示 `ImagePullBackOff` 或 `ErrImagePull`
- `docker pull` 报 `manifest unknown` / `unauthorized` / `i/o timeout`
- 节点上已有镜像的服务正常，需要拉新镜像的起不来

## 常见原因

1. **镜像地址错误或 tag 不存在**：`manifest unknown`
2. **未登录私有仓库**：`unauthorized` / `denied`
3. **网络不通**：拉取超时，常见于境外仓库
4. **磁盘空间不足**：拉不下来，报 no space
5. **镜像架构不匹配**：arm64 节点拉 amd64 镜像

## 排查步骤

1. 看具体错误信息，不同错误对应不同原因
2. 手动 `docker pull <image>` 复现，拿到完整报错
3. 检查是否需要 `docker login`
4. 检查节点磁盘：`df -h /var/lib/docker`
5. 检查镜像架构：`docker manifest inspect <image>`

## 与"容器反复重启"的区别

两者都表现为"服务起不来"，但阶段不同：

- **镜像拉取失败**：容器根本没创建，`docker ps -a` 里看不到运行记录，或状态是 Created
- **容器重启**：容器创建成功过，有日志，退出码可查

**先看容器有没有真正跑起来过**，就能区分。

## 处置建议

- 地址/tag 错误：修正配置
- 私有仓库：配置 imagePullSecret 或登录凭证
- 网络问题：配置镜像加速器，或把镜像同步到内网仓库
- 磁盘不足：清理旧镜像 `docker image prune`
- 架构不匹配：构建多架构镜像，或指定正确平台的镜像

## 验证方式

- 镜像能成功拉取
- 容器正常启动并稳定运行
