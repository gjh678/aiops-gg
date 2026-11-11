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
const http = require("http");

const BOT_ID = (process.env.WECOM_BOT_ID || "").trim();
const BOT_SECRET = (process.env.WECOM_BOT_SECRET || "").trim();
const BASE = (process.env.AIOPS_BASE_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
const ACCESS_TOKEN = (process.env.AIOPS_ACCESS_TOKEN || "").trim();
const CLIENT_PREFIX = (process.env.AIOPS_WECOM_CLIENT_PREFIX || "wecom").trim();
const MAX_CHARS = Number(process.env.WECOM_REPLY_MAX_CHARS || 18000);
const SEND_PORT = Number(process.env.WECOM_BOT_SEND_PORT || 18081);
const SEND_TOKEN = (process.env.WECOM_BOT_SEND_TOKEN || "").trim();
const ALERT_CHAT_ID = (process.env.WECOM_ALERT_CHAT_ID || "").trim();
const ALERT_POLL_MS = Number(process.env.WECOM_ALERT_POLL_MS || 15000);
const ALERT_POLL = (process.env.WECOM_ALERT_POLL || "1") !== "0";

if (!BOT_ID || !BOT_SECRET) {
  console.error("缺少 WECOM_BOT_ID / WECOM_BOT_SECRET，拒绝启动。");
  process.exit(2);
}

const seen = new Set();
const conversations = new Map();
const lastFrames = new Map();
let lastChatKey = "";
let alertPollTimer = null;
let alertSeen = null; // null：首次轮询只建立基线，不补发历史告警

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
  lastFrames.set(key, frame);
  lastChatKey = key;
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

async function sendTextToLastChat(chat, text) {
  const key = chat || lastChatKey;
  if (key) {
    // 智能机器人支持按 chatid 主动发送；单聊场景下 userid 也可作为 chatid 使用。
    return wsClient.sendMessage(key, {
      // 主动推送使用 markdown；text 类型在主动发送通道会被企微拒绝（40008）。
      msgtype: "markdown",
      markdown: { content: String(text).slice(0, MAX_CHARS) },
    });
  }
  const frame = lastFrames.get(key) || lastFrames.get(lastChatKey);
  if (!frame) throw new Error("还没有收到过企微消息，无法确定回复会话");
  return wsClient.replyStream(frame, generateReqId("stream"), String(text).slice(0, MAX_CHARS), true);
}

function formatAlert(alert) {
  const name = alert.alertname || alert.name || "UnknownAlert";
  const severity = alert.severity || "unknown";
  const instance = alert.instance || alert.host || "-";
  const summary = alert.summary || alert.description || "";
  return [
    `⚠️ **告警：${name}**`,
    `> 级别：${severity}`,
    `> 实例：${instance}`,
    summary ? `> 说明：${summary}` : "",
  ].filter(Boolean).join("\n").slice(0, MAX_CHARS);
}

async function pollAlerts() {
  if (!ALERT_POLL) return;
  try {
    const r = await fetch(`${BASE}/api/alerts/recent?limit=30`, { headers: headers() });
    if (!r.ok) return;
    const data = await r.json();
    const items = Array.isArray(data.items) ? data.items : [];
    const firing = items.filter((a) => String(a.status || "").toLowerCase() === "firing");
    const ids = new Set(firing.map((a) => String(a.id || a.fingerprint || "")).filter(Boolean));
    if (alertSeen === null) {
      alertSeen = ids;
      log(`告警轮询基线 ${alertSeen.size} 条；之后的新 firing 告警会主动推送`);
      return;
    }
    const fresh = firing.filter((a) => {
      const id = String(a.id || a.fingerprint || "");
      return id && !alertSeen.has(id);
    });
    for (const alert of fresh) {
      const id = String(alert.id || alert.fingerprint || "");
      alertSeen.add(id);
      try {
        await sendTextToLastChat(ALERT_CHAT_ID, formatAlert(alert));
        log(`主动推送告警 ${id} ${alert.alertname || ""}`);
      } catch (error) {
        log("主动推送告警失败:", error.message || error);
      }
    }
    for (const id of [...alertSeen]) {
      if (!ids.has(id)) alertSeen.delete(id);
    }
  } catch (error) {
    log("告警轮询失败:", error.message || error);
  }
}

function startAlertPolling() {
  if (!ALERT_POLL || alertPollTimer) return;
  void pollAlerts();
  alertPollTimer = setInterval(() => { void pollAlerts(); }, Math.max(5000, ALERT_POLL_MS));
}

const wsClient = new WSClient({
  botId: BOT_ID,
  secret: BOT_SECRET,
  reconnectInterval: 1000,
  maxReconnectAttempts: -1,
  heartbeatInterval: 30000,
});

wsClient.on("authenticated", () => {
  log("企微长连接认证成功，等待消息");
  startAlertPolling();
});
wsClient.on("message.text", (frame) => { void handleText(frame); });
wsClient.on("event.enter_chat", (frame) => {
  wsClient.replyWelcome(frame, {
    msgtype: "text",
    text: { content: "你好，我是 AIOps 助手。可以直接问我服务器状态、告警或工单。" },
  }).catch((error) => log("欢迎语失败:", error.message));
});
wsClient.on("error", (error) => log("WebSocket 错误:", error.message || error));

const sendServer = http.createServer((req, res) => {
  if (req.method !== "POST" || req.url !== "/send") {
    res.writeHead(404, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: false, error: "not found" }));
    return;
  }
  if (SEND_TOKEN) {
    const given = req.headers["x-bridge-token"] || "";
    if (given !== SEND_TOKEN) {
      res.writeHead(401, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: false, error: "unauthorized" }));
      return;
    }
  }
  let body = "";
  req.on("data", (chunk) => {
    body += chunk;
    if (body.length > 64 * 1024) req.destroy();
  });
  req.on("end", async () => {
    try {
      const data = JSON.parse(body || "{}");
      const text = String(data.text || "").trim();
      if (!text) throw new Error("text 不能为空");
      await sendTextToLastChat(String(data.chat || ""), text);
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true }));
    } catch (error) {
      res.writeHead(409, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: false, error: String(error.message || error) }));
    }
  });
});
sendServer.listen(SEND_PORT, "127.0.0.1", () => {
  log(`本地告警发送接口 http://127.0.0.1:${SEND_PORT}/send`);
});

process.on("SIGINT", () => {
  log("收到 SIGINT，断开企微连接");
  if (alertPollTimer) clearInterval(alertPollTimer);
  sendServer.close();
  wsClient.disconnect();
  process.exit(0);
});
process.on("SIGTERM", () => {
  log("收到 SIGTERM，断开企微连接");
  if (alertPollTimer) clearInterval(alertPollTimer);
  sendServer.close();
  wsClient.disconnect();
  process.exit(0);
});

log(`启动企微桥接 bot=${BOT_ID.slice(0, 8)}... base=${BASE}`);
wsClient.connect();
