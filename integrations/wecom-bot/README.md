# 企微智能机器人桥接

把企业微信「智能机器人」通过官方长连接接入 AIOps/OpenClaw 助手。

## 企微后台

1. 企业微信管理后台 → 智能机器人 → 创建机器人；
2. API 模式选择 **使用长连接**；
3. 复制 **Bot ID** 和 **Secret**（Secret 只显示一次）；
4. 把机器人加入需要使用的群，或允许成员单聊。

不需要配置回调 URL、Token 或 EncodingAESKey。

## 启动

```bash
cd integrations/wecom-bot
npm install
cp .env.example .env
# 编辑 .env，填入 WECOM_BOT_ID / WECOM_BOT_SECRET / AIOPS_ACCESS_TOKEN
set -a; . ./.env; set +a
npm start
```

成功时会看到：

```text
启动企微桥接 bot=xxxxxxxx... base=http://127.0.0.1:8000
企微长连接认证成功，等待消息
```

然后直接在企微里给机器人发：

```text
帮我看一下当前服务器状态
```

长期运行可复制 `wecom-bot.service` 到 `/etc/systemd/system/`，然后：

```bash
systemctl daemon-reload
systemctl enable --now wecom-bot
journalctl -u wecom-bot -f
```

桥接会把 `lastAlert / alertSeen / lastChatKey / activeCase` 持久化到
`WECOM_BOT_STATE_PATH`（默认 `./state/wecom-bot-state.json`，权限 0600）。
进程重启后会恢复最近告警和运行中的任务，不会重新补发全部历史告警。

本地健康检查：

```text
GET http://127.0.0.1:18081/health
```

返回 `authenticated / uptime_s / last_alert_id / active_case_id`，可直接接入
systemd 或外部探针。`wecom-bot.service` 已配置 `StateDirectory`、自动重启和
基础 systemd hardening。

## 主动发送 / 告警测试

桥接进程还提供一个只监听本机的接口：

```text
POST http://127.0.0.1:18081/send
{"chat":"GaoJingHao","text":"⚠️ **告警标题**\n> 告警内容"}
```

如果省略 `chat`，会发送到最近一次收到消息的会话。该接口默认不鉴权；
如需开放给其他进程使用，在 `.env` 设置 `WECOM_BOT_SEND_TOKEN`，请求时带
`X-Bridge-Token`。

注意：企微主动发送通道使用 `markdown` 消息，`text` 类型会被企微以
`40008 invalid message type` 拒绝。

## 自动告警推送

桥接进程默认每 15 秒轮询一次 AIOps 的 `/api/alerts/recent`：

- 首次启动只建立基线，不补发历史告警
- 之后新增的 `firing` 告警会自动发到 `WECOM_ALERT_CHAT_ID` 指定的单聊
- 留空 `WECOM_ALERT_CHAT_ID` 时发到最近一次收到消息的会话
- 可用 `WECOM_ALERT_POLL=0` 关闭轮询

已实测：创建 `WeComAutoAlertTest` 告警后，桥接日志出现：

```text
主动推送告警 2a096f4720 WeComAutoAlertTest
```

## 企微回复后启动多岗协同

新告警推送时会附带提示：

```text
回复「处理」启动多岗协同
```

收到告警后，在单聊回复以下任一命令即可启动：

```text
处理
诊断
开始
多岗协同
处理 <告警ID>
```

桥接会调用 AIOps 的 `/api/team/jobs`，然后轮询任务状态。任务完成后自动把
根因、处置方案和工单状态以文字发回同一单聊；任务停在
`awaiting_approval` 时不会自动执行处置命令。

## 群聊 @ 机器人无响应排查

先看桥接是否真的在线：

```bash
systemctl status wecom-bot
curl -sS http://127.0.0.1:18081/health
journalctl -u wecom-bot --no-pager -n 80
```

重点看日志里有没有：

```text
企微长连接认证成功，等待消息
收到消息 chat=... chattype=group ...
```

如果看到：

```text
disconnected_event
New connection established, server disconnected this connection
```

说明同一个机器人有另一个长连接，当前实例被企微顶下线了。每个机器人同一时间只能有一个有效长连接；桥接现在会在这种情况下退出，由 systemd 自动重启。

如果日志完全没有 `收到消息 chattype=group`，说明群消息没有到达桥接，需检查：

- 机器人是否已加入该群；
- 群里是否允许 @ 机器人；
- 是否 @ 了正确的机器人；
- 企微后台是否开启该机器人的群聊能力。

## 流式回复

桥接调用 AIOps 的 `/api/chat/conversations/{id}/messages/stream`，把 token 逐段转成企微流式消息：

```text
收到问题
→ 立刻回复“正在思考…”
→ 每隔约 150ms 更新已生成的内容
→ 收到 done 后发送 finish=true
```

可用环境变量调整：

```text
WECOM_STREAM_INTERVAL_MS=150
```

如果 AIOps 服务不支持流式接口或中途断开，桥接会发一条最终的“助手暂时不可用”消息，不会留下半个流。

## 注意

- 每个机器人同时只能保持一个有效长连接；不要同时启多个相同机器人实例。
- 桥接进程需要能访问 AIOps 的 `/api/chat` 接口。
- Secret 只从环境变量读取，不会写入日志或代码。
- 目前只处理文本消息；图片、语音、文件暂不进入助手。
- 如果 AIOps 平台配置了 `ACCESS_TOKEN`，`AIOPS_ACCESS_TOKEN` 必须填同一个值。
