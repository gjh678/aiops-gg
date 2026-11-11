#!/usr/bin/env node
/**
 * 企业微信智能机器人 → AIOps/OpenClaw 助手桥接
 *
 * 企微智能机器人使用长连接（不是回调 URL）：
 *   Bot ID + Secret -> wss://openws.work.weixin.qq.com
 *
 * 必填环境变量：
 *   WECOM_BOT_ID
 *   WECOM_BOT_SECRET
 *   AIOPS_BASE_URL        默认 http://127.0.0.1:8000
 *   AIOPS_ACCESS_TOKEN    平台 ACCESS_TOKEN（服务端未启用鉴权时可留空）
 *
 * 安全：
 *   - Secret 只从环境变量读取，不写入日志/不落盘
 *   - 消息按 msgid 去重
 *   - 每个企微 chatid 固定映射一个 AIOps 会话
 */
"use strict";

const { WSClient, generateReqId } = require("@wecom/aibot-node-sdk");

const BOT_ID = (process.env.WECOM_BOT_ID || "").trim();
const BOT_SECRET = (process.env.WECOM_BOT_SECRET || "").trim();
const BASE = (process.env.AIOPS_BASE_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
const ACCESS_TOKEN = (process.env.AIOPS_ACCESS_TOKEN || "").trim();
const CLIENT_PREFIX = (process.env.AIOPS_WECOM_CLIENT_PREFIX || "wecom").trim();
const MAX_CHARS = Number(process.env.WECOM_REPLY_MAX_CHARS || 18000);

if (!BOT_ID || !BOT_SECRET) {
  console.error("缺少 WECOM_BOT_ID / WECOM_BOT_SECRET，拒绝启动。");
  process.exit(2);
}

const seen = new Set();
const conversations = new Map();

function log(...args) {
  console.log(new Date().toISOString(), ...args);
}

function headers() {
  const h = { "Content-Type": "application/json" };
  if (ACCESS_TOKEN) h["X-Access-Token"] = ACCESS_TOKEN;
  return h;
}

async function ensureConversation(key) {
  if (conversations.has(key)) return conversations.get(key);
  const clientId = `${CLIENT_PREFIX}:${key}`.slice(0, 180);
  const create = await fetch(`${BASE}/api/chat/conversations`, {
    method: "POST",
    headers: { ...headers(), "X-Client-Id": clientId },
    body: JSON.stringify({ title: `企微 ${key.slice(-8)}` }),
  });
  if (!create.ok) {
    throw new Error(`创建 AIOps 会话失败 HTTP ${create.status}: ${(await create.text()).slice(0, 200)}`);
  }
  const data = await create.json();
  conversations.set(key, { id: data.id, clientId });
  return conversations.get(key);
}

async function askAIOps(text, key) {
  const conv = await ensureConversation(key);
  const r = await fetch(`${BASE}/api/chat/conversations/${encodeURIComponent(conv.id)}/messages`, {
    method: "POST",
    headers: { ...headers(), "X-Client-Id": conv.clientId },
    body: JSON.stringify({ content: text }),
  });
  const raw = await r.text();
  if (!r.ok) throw new Error(`AIOps 助手失败 HTTP ${r.status}: ${raw.slice(0, 250)}`);
  const data = JSON.parse(raw);
  return String((data.assistant_message && data.assistant_message.content) || "助手没有返回内容。").slice(0, MAX_CHARS);
}

function frameKey(frame) {
  const body = frame.body || {};
  return String(body.chatid || (body.from && body.from.userid) || "unknown");
}

function frameText(frame) {
  const body = frame.body || {};
  return String((body.text && body.text.content) || body.content || "").trim();
}

function frameMessageId(frame) {
  return String((frame.body && (frame.body.msgid || frame.body.message_id)) || "");
}

async function handleText(frame) {
  const text = frameText(frame);
  const key = frameKey(frame);
  const msgid = frameMessageId(frame);
  if (!text) return;
  if (msgid && seen.has(msgid)) return;
  if (msgid) seen.add(msgid);
  if (seen.size > 5000) {
    // 简单限制内存；生产可换 SQLite
    for (const id of seen) { seen.delete(id); if (seen.size <= 3000) break; }
  }

  log(`收到消息 chat=${key} msgid=${msgid || "-"} text=${text.slice(0, 80)}`);
  try {
    const reply = await askAIOps(text, key);
    await wsClient.replyStream(frame, generateReqId("stream"), reply || "助手没有返回内容。", true);
  } catch (error) {
    log("处理消息失败:", error.message);
    try {
      await wsClient.replyStream(
        frame,
        generateReqId("stream"),
        `助手暂时不可用：${String(error.message || error).slice(0, 300)}`,
        true
      );
    } catch (replyError) {
      log("回退回复也失败:", replyError.message);
    }
  }
}

const wsClient = new WSClient({
  botId: BOT_ID,
  secret: BOT_SECRET,
  reconnectInterval: 1000,
  maxReconnectAttempts: -1,
  heartbeatInterval: 30000,
});

wsClient.on("authenticated", () => log("企微长连接认证成功，等待消息"));
wsClient.on("message.text", (frame) => { void handleText(frame); });
wsClient.on("event.enter_chat", (frame) => {
  wsClient.replyWelcome(frame, {
    msgtype: "text",
    text: { content: "你好，我是 AIOps 助手。可以直接问我服务器状态、告警或工单。" },
  }).catch((error) => log("欢迎语失败:", error.message));
});
wsClient.on("error", (error) => log("WebSocket 错误:", error.message || error));

process.on("SIGINT", () => {
  log("收到 SIGINT，断开企微连接");
  wsClient.disconnect();
  process.exit(0);
});
process.on("SIGTERM", () => {
  log("收到 SIGTERM，断开企微连接");
  wsClient.disconnect();
  process.exit(0);
});

log(`启动企微桥接 bot=${BOT_ID.slice(0, 8)}... base=${BASE}`);
wsClient.connect();
