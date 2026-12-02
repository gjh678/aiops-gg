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
const fs = require("fs");
const http = require("http");
const path = require("path");

const BOT_ID = (process.env.WECOM_BOT_ID || "").trim();
const BOT_SECRET = (process.env.WECOM_BOT_SECRET || "").trim();
const BASE = (process.env.AIOPS_BASE_URL || "http://127.0.0.1:8000").replace(/\/+$/, "");
const ACCESS_TOKEN = (process.env.AIOPS_ACCESS_TOKEN || "").trim();
const CLIENT_PREFIX = (process.env.AIOPS_WECOM_CLIENT_PREFIX || "wecom").trim();
const MAX_CHARS = Number(process.env.WECOM_REPLY_MAX_CHARS || 18000);
const STREAM_INTERVAL_MS = Number(process.env.WECOM_STREAM_INTERVAL_MS || 100);
const SEND_PORT = Number(process.env.WECOM_BOT_SEND_PORT || 18081);
const SEND_TOKEN = (process.env.WECOM_BOT_SEND_TOKEN || "").trim();
const ALERT_CHAT_ID = (process.env.WECOM_ALERT_CHAT_ID || "").trim();
const ALERT_POLL_MS = Number(process.env.WECOM_ALERT_POLL_MS || 15000);
const ALERT_POLL = (process.env.WECOM_ALERT_POLL || "1") !== "0";
const TEAM_POLL_MS = Number(process.env.WECOM_TEAM_POLL_MS || 5000);
const TEAM_MAX_WAIT_MS = Number(process.env.WECOM_TEAM_MAX_WAIT_MS || 600000);
const APPROVAL_POLL_MS = Number(process.env.WECOM_APPROVAL_POLL_MS || 10000);
const APPROVAL_POLL = (process.env.WECOM_APPROVAL_POLL || "1") !== "0";
const WORKBENCH_URL = process.env.AIOPS_WORKBENCH_URL || "http://47.99.2.222:8000/workbench";
const STATE_PATH = process.env.WECOM_BOT_STATE_PATH || path.join(__dirname, "state", "wecom-bot-state.json");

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
let lastAlert = null;
let lastAlertChatKey = "";
let teamJob = null; // {caseId, chat, alert, startedAt, busy}
let teamPollTimer = null;
let approvalSeen = null; // null：首次轮询只建立基线，不补发历史待批准工单
let approvalPollTimer = null;
let authenticated = false;
const STARTED_AT = Date.now();

function log(...args) {
  console.log(new Date().toISOString(), ...args);
}

function clipUtf8(text, maxBytes = 4000) {
  let out = "";
  for (const ch of String(text)) {
    if (Buffer.byteLength(out + ch, "utf8") > maxBytes) break;
    out += ch;
  }
  return out;
}

function saveState() {
  try {
    fs.mkdirSync(path.dirname(STATE_PATH), { recursive: true });
    const payload = {
      lastAlert,
      lastChatKey,
      alertSeen: alertSeen ? [...alertSeen].slice(-2000) : null,
      approvalSeen: approvalSeen ? [...approvalSeen].slice(-2000) : null,
      seen: [...seen].slice(-2000),
      teamJob: teamJob ? {
        caseId: teamJob.caseId,
        chat: teamJob.chat,
        alert: teamJob.alert,
        startedAt: teamJob.startedAt,
        done: Boolean(teamJob.done),
      } : null,
    };
    const tmp = `${STATE_PATH}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(payload), { mode: 0o600 });
    fs.renameSync(tmp, STATE_PATH);
  } catch (error) {
    log("持久化状态失败:", error.message || error);
  }
}

function loadState() {
  try {
    if (!fs.existsSync(STATE_PATH)) return;
    const data = JSON.parse(fs.readFileSync(STATE_PATH, "utf8"));
    if (data.lastAlert) lastAlert = data.lastAlert;
    if (data.lastChatKey) lastChatKey = String(data.lastChatKey);
    if (Array.isArray(data.alertSeen)) alertSeen = new Set(data.alertSeen.map(String));
    if (Array.isArray(data.approvalSeen)) approvalSeen = new Set(data.approvalSeen.map(String));
    if (Array.isArray(data.seen)) data.seen.forEach((id) => seen.add(String(id)));
    if (data.teamJob && data.teamJob.caseId) {
      teamJob = {
        ...data.teamJob,
        busy: false,
        done: Boolean(data.teamJob.done),
      };
    }
    log(`已恢复桥接状态：alert=${lastAlert ? (lastAlert.id || lastAlert.fingerprint || "-") : "-"} case=${teamJob ? teamJob.caseId : "-"}`);
  } catch (error) {
    log("读取持久化状态失败，按空状态启动:", error.message || error);
  }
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

function makeStreamReply(frame, streamId) {
  let text = "";
  let lastSent = "";
  let timer = null;
  let sending = false;
  let closed = false;
  let streamError = null;

  async function send(content, finish) {
    const body = clipUtf8(content || (finish ? "助手没有返回内容。" : "正在思考…"), 20000);
    await wsClient.replyStream(frame, streamId, body, Boolean(finish));
  }

  function schedule() {
    if (closed || timer || sending) return;
    timer = setTimeout(() => {
      timer = null;
      void pump();
    }, STREAM_INTERVAL_MS);
  }

  async function pump() {
    if (closed || sending || text === lastSent) return;
    sending = true;
    const snapshot = text;
    try {
      await send(snapshot, false);
      lastSent = snapshot;
    } catch (error) {
      streamError = error;
      closed = true;
      log("流式中间消息发送失败:", error.message || error);
    } finally {
      sending = false;
    }
    if (!closed && text !== lastSent) schedule();
  }

  async function waitIdle() {
    while (sending) await new Promise((resolve) => setTimeout(resolve, 10));
  }

  return {
    async start() {
      await send("正在思考…", false);
      lastSent = "正在思考…";
    },
    // 只追加文本，不等待企微回执；否则回执慢会反压 SSE，整条流变慢。
    push(delta) {
      text += String(delta || "");
      schedule();
    },
    async finish(finalText) {
      if (finalText) text = String(finalText);
      closed = true;
      if (timer) { clearTimeout(timer); timer = null; }
      await waitIdle();
      if (streamError) throw streamError;
      await send(text || "助手没有返回内容。", true);
    },
    async fail(message) {
      text = String(message || "助手暂时不可用");
      closed = true;
      if (timer) { clearTimeout(timer); timer = null; }
      await waitIdle();
      await send(text, true);
    },
  };
}

async function askAIOpsStream(text, key, onToken) {
  const conv = await ensureConversation(key);
  const r = await fetch(`${BASE}/api/chat/conversations/${encodeURIComponent(conv.id)}/messages/stream`, {
    method: "POST",
    headers: { ...headers(), "X-Client-Id": conv.clientId },
    body: JSON.stringify({ content: text }),
  });
  if (!r.ok) {
    const raw = await r.text();
    throw new Error(`AIOps 流式助手失败 HTTP ${r.status}: ${raw.slice(0, 250)}`);
  }
  if (!r.body) throw new Error("AIOps 流式助手没有返回响应体");

  const reader = r.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalText = "";
  let tokenCount = 0;
  const startedAt = Date.now();

  async function handleEvent(event) {
    if (!event || typeof event !== "object") return;
    if (event.type === "token") {
      const delta = String(event.text || "");
      finalText += delta;
      if (delta) tokenCount += 1;
      if (delta && onToken) await onToken(delta);
    } else if (event.type === "done") {
      if (event.text) finalText = String(event.text);
    } else if (event.type === "error") {
      throw new Error(String(event.text || "AIOps 流式回答失败"));
    }
  }

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const chunks = buffer.split("\n\n");
      buffer = chunks.pop() || "";
      for (const chunk of chunks) {
        const line = chunk.split("\n").find((item) => item.trim().startsWith("data:"));
        if (!line) continue;
        const raw = line.trim().slice(5).trim();
        if (!raw) continue;
        let event;
        try { event = JSON.parse(raw); } catch { continue; }
        await handleEvent(event);
      }
    }
    if (buffer.trim()) {
      const line = buffer.split("\n").find((item) => item.trim().startsWith("data:"));
      if (line) {
        const raw = line.trim().slice(5).trim();
        try { await handleEvent(JSON.parse(raw)); } catch (error) { if (String(error.message || "").includes("AIOps 流式")) throw error; }
      }
    }
  } finally {
    try { reader.releaseLock(); } catch {}
  }
  log(`流式回答完成 tokens=${tokenCount} duration_ms=${Date.now() - startedAt}`);
  return finalText;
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

function isTeamCommand(text) {
  const t = String(text || "").trim();
  if (t.length > 32) return false;
  const head = /^(?:请|帮我|给我)?\s*(?:开始|启动|执行|处理|诊断|分析|跑|(?:多岗|三岗)?协同)/i;
  if (!head.test(t)) return false;
  return /^(?:请|帮我|给我)?\s*(?:开始|启动|执行|处理|诊断|分析|跑|(?:多岗|三岗)?协同)(?:[\s的]*(?:一下|这个|当前|最近的|告警|处理|诊断|多岗|三岗|协同))*\s*(?:[A-Za-z0-9]{6,})?\s*$/i.test(t);
}

function isStatusCommand(text) {
  return /^(?:状态|进度|查看进度|怎么样了|好了吗|好了没|完成了吗)\s*$/i.test(String(text || "").trim());
}

// 自动处置：由系统身份触发「批准 + 执行 + 采证」，工单记为系统操作而非人工修复。
const BOT_ACTOR = (process.env.WECOM_BOT_ACTOR || "aiops-agent").trim();
// 赛前默认关闭：比赛要求工作台人工审批，禁止机器人代批/批量开案。
const BATCH_ENABLED = String(process.env.WECOM_BATCH_ENABLED || "off").toLowerCase() === "on";
const AUTO_DISPOSE_ENABLED = String(process.env.WECOM_AUTO_DISPOSE || "off").toLowerCase() === "on";

function isAutoRemedyCommand(text) {
  return /^(?:请|帮我|给我)?\s*(?:自动处置|自动处理|自动修复|一键处置|批准执行|执行处置|执行方案)\s*(?:[A-Za-z0-9_-]{6,})?\s*$/i.test(
    String(text || "").trim()
  );
}

async function runAutoRemedy(chat, explicitCaseId = "") {
  if (!AUTO_DISPOSE_ENABLED) {
    await sendTextToLastChat(chat, "⛔ **自动处置已在赛前关闭**\n> 比赛演示只允许在工作台人工审批执行。");
    return;
  }
  const caseId = String(explicitCaseId || (teamJob && teamJob.caseId) || "").trim();
  if (!caseId) {
    await sendTextToLastChat(chat, "没有可处置的工单：请先回复「处理」启动多岗协同，或回复「自动处置 <工单号>」。");
    return;
  }
  // 先看平台开关：自动修复关闭时不允许机器人代执行，必须让人在平台手动开启。
  try {
    const sr = await fetch(`${BASE}/api/system/switches`, { headers: headers() });
    if (sr.ok) {
      const sd = await sr.json();
      const sw = sd.switches || {};
      const open = sw.allow_execute === true && String(sw.execution_mode || "") === "approval_required";
      if (!open) {
        await sendTextToLastChat(
          chat,
          [
            `⛔ **自动修复当前关闭**，无法自动处置`,
            `> 工单：${caseId}`,
            `> 执行链：${sw.execution_mode || "-"}　底层开关：${sw.allow_execute ? "开" : "关"}`,
            `> 请在平台工作台底部「控制状态」点「自动修复」按钮手动开启，再回复「自动处置」。`,
          ].join("\n")
        );
        log(`自动处置被拒（开关关闭） case=${caseId}`);
        return;
      }
    }
  } catch (error) {
    log("读取开关失败，按关闭处理:", error.message);
    await sendTextToLastChat(chat, `⛔ 无法确认自动修复开关状态，已拒绝自动处置。请在工作台确认后重试。`);
    return;
  }
  const r = await fetch(`${BASE}/api/team/${encodeURIComponent(caseId)}/approve-execute`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ actor: BOT_ACTOR, note: "企业微信指令：自动处置" }),
  });
  const raw = await r.text();
  if (!r.ok) {
    let detail = raw;
    try { detail = JSON.parse(raw).detail || raw; } catch { /* 保留原始文本 */ }
    await sendTextToLastChat(chat, `⛔ **自动处置未执行**\n> 工单：${caseId}\n> 原因：${String(detail).slice(0, 300)}`);
    return;
  }
  let data = {};
  try { data = JSON.parse(raw); } catch { /* 忽略解析失败 */ }
  let detailCase = data;
  try {
    const g = await fetch(`${BASE}/api/team/${encodeURIComponent(caseId)}`, { headers: headers() });
    if (g.ok) detailCase = await g.json();
  } catch { /* 用 approve-execute 的返回兜底 */ }
  const status = detailCase.status || data.status || "-";
  const records = (detailCase.remediation && detailCase.remediation.execution_records) || [];
  const last = records.length ? records[records.length - 1] : {};
  const verdict = ((detailCase.verification || {}).evidence) || {};
  const lines = [
    `🛠 **自动处置结果：${caseId}**`,
    `> 工单状态：${status}`,
    `> 执行身份：${BOT_ACTOR}（系统操作）`,
    `> 执行动作：${last.command || "-"}`,
    `> exit_code：${last.exit_code === undefined || last.exit_code === null ? "-" : last.exit_code}（dry_run=${last.dry_run === undefined ? "-" : last.dry_run}）`,
    `> 采证：${verdict.passed === true ? "通过" : verdict.passed === false ? "未通过" : "未采证"}`,
  ];
  if (verdict.reason || verdict.detail) lines.push(`> 采证说明：${String(verdict.reason || verdict.detail).slice(0, 200)}`);
  if (last.stdout) lines.push("", "**执行输出**", "```", String(last.stdout).slice(0, 500), "```");
  if (String(status) === "closed") {
    lines.push("", "✅ 已自动关单；如需留档请回复「状态」查看工单。");
  } else {
    lines.push("", "⏸️ 未自动关单：处置动作不是平台登记的写操作，或采证未通过。请人工复核后在工作台关单。");
  }
  await sendTextToLastChat(chat, lines.join("\n"));
  log(`自动处置完成 case=${caseId} status=${status} actor=${BOT_ACTOR}`);
}

function alertQuery(alert) {
  return `告警 ${alert.alertname || alert.name || alert.id}，实例 ${alert.instance || alert.host || "-"}，级别 ${alert.severity || "unknown"}。${alert.summary || alert.description || ""}`.trim();
}

function formatTeamResult(job, alert) {
  const result = job.result || {};
  const status = String(result.status || job.state || "");
  const diagnosis = result.diagnosis || {};
  const remediation = result.remediation || {};
  const closure = result.closure || {};
  const rootRaw = diagnosis.root_cause;
  const root = rootRaw && rootRaw !== "none" ? rootRaw : "未发现故障";
  const conclusion = diagnosis.conclusion || diagnosis.summary || "";
  const remSummary = remediation.summary || "";
  const steps = Array.isArray(remediation.steps) ? remediation.steps : [];
  const lines = [
    `🤖 **多岗协同结果：${alert.alertname || alert.id}**`,
    `> 工单：${job.case_id || job.job_id || "-"}`,
    `> 状态：${status}`,
    `> 根因：${root}`,
    conclusion ? `> 结论：${conclusion}` : "",
    remSummary ? `> 处置：${remSummary}` : "",
  ];
  if (String(status).toLowerCase() === "failed" || String(status).toLowerCase() === "aborted") {
    lines.push(`> 失败原因：${job.error || result.stop_reason || "多岗协同未完成"}`);
  }
  if (steps.length) {
    lines.push("", "**处置步骤**");
    steps.slice(0, 6).forEach((step, i) => {
      const text = typeof step === "string" ? step : (step.command || step.action || step.description || JSON.stringify(step));
      lines.push(`${i + 1}. ${text}`);
    });
  }
  if (status === "awaiting_approval") {
    lines.push("", "⏸️ 结论已生成，停在待人工审批；确认处置前不会自动执行。");
  } else if (status === "closed") {
    lines.push("", `✅ 已闭环${closure.report ? `：${String(closure.report).slice(0, 300)}` : ""}`);
  }
  return lines.filter((line) => line !== "").join("\n").slice(0, 4000);
}

async function findAlert(alertId) {
  try {
    const r = await fetch(`${BASE}/api/alerts/recent?limit=30`, { headers: headers() });
    if (!r.ok) return null;
    const data = await r.json();
    return (data.items || []).find((a) => String(a.id) === String(alertId)) || null;
  } catch {
    return null;
  }
}

async function startTeamJob(chat, frame, alert, explicitId = "") {
  if (teamJob && !teamJob.done) {
    await sendTextToLastChat(chat, `已有诊断任务运行中：${teamJob.caseId}`);
    return;
  }
  const picked = explicitId ? await findAlert(explicitId) : alert;
  if (!picked) {
    await sendTextToLastChat(chat, "当前没有待处理的告警。请等一条告警推送，或回复「诊断 <告警ID>」。");
    return;
  }
  const payload = {
    alert_id: explicitId || String(picked.id || ""),
    query: alertQuery(picked),
    source: "wecom",
  };
  const r = await fetch(`${BASE}/api/team/jobs`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify(payload),
  });
  const raw = await r.text();
  if (!r.ok) {
    throw new Error(`启动多岗协同失败 HTTP ${r.status}: ${raw.slice(0, 250)}`);
  }
  let data;
  try { data = JSON.parse(raw); } catch { data = {}; }
  const caseId = String(data.case_id || data.job_id || "");
  if (!caseId) throw new Error("启动多岗协同失败：未返回 case_id");
  teamJob = {
    caseId,
    chat,
    alert: picked,
    startedAt: Date.now(),
    busy: false,
    done: false,
  };
  await sendTextToLastChat(chat, `🚀 已启动多岗协同\n> 告警：${picked.alertname || picked.id}\n> 工单：${caseId}\n> 正在调度 → 诊断 → 处置，完成后自动把结果发给你。`);
  saveState();
  log(`多岗协同启动 case=${caseId} alert=${payload.alert_id || "-"}`);
  startTeamPolling();
  // 立即触发一次轮询，避免刚启动时看不到状态
  void pollTeamJob();
  if (frame) lastFrames.set(chat, frame);
}

async function pollTeamJob() {
  if (!teamJob || teamJob.done || teamJob.busy) return;
  teamJob.busy = true;
  try {
    const r = await fetch(`${BASE}/api/team/jobs/${encodeURIComponent(teamJob.caseId)}`, { headers: headers() });
    if (!r.ok) throw new Error(`查询任务失败 HTTP ${r.status}`);
    const data = await r.json();
    const state = String(data.state || "");
    if (state === "running") {
      if (Date.now() - teamJob.startedAt > TEAM_MAX_WAIT_MS) {
        await sendTextToLastChat(teamJob.chat, `⏳ 多岗协同仍在运行：${teamJob.caseId}\n超过等待时限，任务未中断；可稍后回复「状态」查询。`);
        teamJob.done = true;
        saveState();
        if (teamPollTimer) clearInterval(teamPollTimer);
        teamPollTimer = null;
      }
      return;
    }
    const text = formatTeamResult(data, teamJob.alert);
    await sendTextToLastChat(teamJob.chat, text);
    log(`多岗协同结束 case=${teamJob.caseId} state=${state}`);
    teamJob.done = true;
    saveState();
    if (teamPollTimer) clearInterval(teamPollTimer);
    teamPollTimer = null;
  } catch (error) {
    log(`多岗协同查询失败 case=${teamJob.caseId}:`, error.message || error);
    if (Date.now() - teamJob.startedAt > TEAM_MAX_WAIT_MS) {
      await sendTextToLastChat(teamJob.chat, `多岗协同查询失败：${String(error.message || error).slice(0, 300)}`).catch(() => {});
      teamJob.done = true;
      saveState();
      if (teamPollTimer) clearInterval(teamPollTimer);
      teamPollTimer = null;
    }
  } finally {
    teamJob.busy = false;
  }
}

function startTeamPolling() {
  if (teamPollTimer) return;
  teamPollTimer = setInterval(() => { void pollTeamJob(); }, Math.max(2000, TEAM_POLL_MS));
}

// ---------- 批量：依次诊断 / 依次处置（审批人） ----------

const BATCH_MAX_ALERTS = Number(process.env.WECOM_BATCH_MAX || 5);
const JOB_WAIT_MS = Number(process.env.WECOM_JOB_WAIT_MS || 240000);

function isBatchTeamCommand(text) {
  const t = String(text || "").trim();
  return /(?:全部|所有|未处理|未诊断|新的|剩下的|待处理)[的\s]*告警/.test(t)
    && /(?:依次|逐个|挨个|批量|都|全部)?\s*(?:诊断|分析|处理)/.test(t);
}

function isBatchRemedyCommand(text) {
  const t = String(text || "").trim();
  if (/^自动处置\s*C/i.test(t)) return false;
  return /(?:工单)?(?:自动处置|自动处理|依次处置|批量处置)/.test(t)
    || /(?:处置|处理)[的\s]*(?:全部|所有|已诊断)[的\s]*工单/.test(t);
}

function parseApprover(text) {
  const m = String(text || "").match(/审批人\s*[:：]?\s*([^\s，,。；;]{1,20})/);
  return m ? m[1].trim() : "";
}

async function waitJobDone(caseId) {
  const started = Date.now();
  while (Date.now() - started < JOB_WAIT_MS) {
    const r = await fetch(`${BASE}/api/team/jobs/${encodeURIComponent(caseId)}`, { headers: headers() });
    if (!r.ok) throw new Error(`查询任务失败 HTTP ${r.status}`);
    const data = await r.json();
    if (String(data.state || "") !== "running") return data;
    await new Promise((res) => setTimeout(res, 3000));
  }
  return { state: "timeout", case_id: caseId };
}

async function runBatchTeam(chat, frame, onlyUnhandled) {
  if (!BATCH_ENABLED) {
    await sendTextToLastChat(chat, "⛔ **批量诊断已在赛前关闭**\n> 请在工作台逐条诊断，或让业务探针自动开案。");
    return;
  }
  if (teamJob && !teamJob.done) {
    await sendTextToLastChat(chat, `已有诊断任务运行中：${teamJob.caseId}，请等它结束后再批量。`);
    return;
  }
  let items = [];
  try {
    const r = await fetch(`${BASE}/api/alerts/recent?limit=40`, { headers: headers() });
    const data = await r.json();
    items = (data.items || []).filter((a) => String(a.status || "").toLowerCase() === "firing" && !a.silenced);
  } catch (error) {
    await sendTextToLastChat(chat, `读取告警失败：${String(error.message || error).slice(0, 200)}`);
    return;
  }
  if (onlyUnhandled) items = items.filter((a) => !a.case_id);
  if (!items.length) {
    await sendTextToLastChat(chat, onlyUnhandled ? "没有未处理的告警。" : "当前没有 firing 告警。");
    return;
  }
  const picked = items.slice(0, BATCH_MAX_ALERTS);
  await sendTextToLastChat(
    chat,
    `🚀 开始依次诊断 ${picked.length} 条告警${items.length > picked.length ? `（共 ${items.length} 条，本轮先做 ${picked.length} 条）` : ""}；每条结束我会单独发你结论。`
  );
  const summary = [];
  for (const alert of picked) {
    try {
      const payload = { alert_id: String(alert.id || ""), query: alertQuery(alert), source: "wecom" };
      const r = await fetch(`${BASE}/api/team/jobs`, { method: "POST", headers: headers(), body: JSON.stringify(payload) });
      const raw = await r.text();
      if (!r.ok) throw new Error(`HTTP ${r.status}: ${raw.slice(0, 150)}`);
      let d = {};
      try { d = JSON.parse(raw); } catch { /* ignore */ }
      const caseId = String(d.case_id || d.job_id || "");
      if (!caseId) throw new Error("未返回 case_id");
      teamJob = { caseId, chat, alert, startedAt: Date.now(), busy: false, done: false };
      saveState();
      const job = await waitJobDone(caseId);
      await sendTextToLastChat(chat, formatTeamResult(job, alert));
      summary.push(`${caseId} · ${alert.alertname || alert.id} · ${String(job.result?.status || job.state || "-")}`);
    } catch (error) {
      await sendTextToLastChat(chat, `⚠️ 诊断失败：${alert.alertname || alert.id}\n> ${String(error.message || error).slice(0, 200)}`);
      summary.push(`${alert.alertname || alert.id} · 失败`);
    }
  }
  teamJob = null;
  saveState();
  await sendTextToLastChat(
    chat,
    ["✅ **目前全部告警已经诊断完毕**", "", "**汇总**", ...summary.map((s) => `- ${s}`),
     "", "看完各自根因与处置方案后，可回复：「工单自动处置，审批人 张三」。"].join("\n")
  );
  if (frame) lastFrames.set(chat, frame);
}

async function runBatchRemedy(chat, actor) {
  if (!BATCH_ENABLED || !AUTO_DISPOSE_ENABLED) {
    await sendTextToLastChat(chat, "⛔ **批量自动处置已在赛前关闭**\n> 比赛演示只允许在工作台人工审批执行。");
    return;
  }
  let cases = [];
  try {
    const r = await fetch(`${BASE}/api/team/cases?limit=50`, { headers: headers() });
    const data = await r.json();
    cases = (data.cases || []).filter((c) => ["awaiting_approval", "approved"].includes(String(c.status || "")));
  } catch (error) {
    await sendTextToLastChat(chat, `读取工单失败：${String(error.message || error).slice(0, 200)}`);
    return;
  }
  if (!cases.length) {
    await sendTextToLastChat(chat, "没有待处置的工单（awaiting_approval / approved）。");
    return;
  }
  let sw = {};
  try {
    const sr = await fetch(`${BASE}/api/system/switches`, { headers: headers() });
    sw = (await sr.json()).switches || {};
  } catch { /* 下面按关闭处理 */ }
  if (!(sw.allow_execute === true && String(sw.execution_mode || "") === "approval_required")) {
    await sendTextToLastChat(chat, "⛔ **自动修复当前关闭**\n> 请在平台工作台底部「控制状态」点「自动处置」开启后再试。");
    return;
  }
  const who = String(actor || BOT_ACTOR).trim();
  await sendTextToLastChat(chat, `🛠 开始依次处置 ${cases.length} 张工单，执行身份（审批人）：${who}`);
  const summary = [];
  for (const c of cases) {
    const caseId = String(c.case_id || "");
    try {
      const r = await fetch(`${BASE}/api/team/${encodeURIComponent(caseId)}/approve-execute`, {
        method: "POST",
        headers: headers(),
        body: JSON.stringify({ actor: who, note: "企业微信批量自动处置" }),
      });
      const raw = await r.text();
      let d = {};
      try { d = JSON.parse(raw); } catch { /* ignore */ }
      if (!r.ok) {
        await sendTextToLastChat(chat, `⚠️ ${caseId} 未执行\n> ${String(d.detail || raw).slice(0, 200)}`);
        summary.push(`${caseId} · 拒绝`);
        continue;
      }
      let detail = d;
      try {
        const g = await fetch(`${BASE}/api/team/${encodeURIComponent(caseId)}`, { headers: headers() });
        if (g.ok) detail = await g.json();
      } catch { /* 用返回兜底 */ }
      const status = String(detail.status || d.status || "-");
      const recs = (detail.remediation && detail.remediation.execution_records) || [];
      const last = recs.length ? recs[recs.length - 1] : {};
      const verdict = ((detail.verification || {}).evidence) || {};
      await sendTextToLastChat(
        chat,
        [
          `🛠 **${caseId}**`,
          `> 状态：${status}`,
          `> 执行：${last.command || "-"}（exit=${last.exit_code === null || last.exit_code === undefined ? "-" : last.exit_code}, dry_run=${last.dry_run}）`,
          `> 采证：${verdict.passed === true ? "通过" : verdict.passed === false ? "未通过" : "未采证"}`,
        ].join("\n")
      );
      summary.push(`${caseId} · ${status}`);
    } catch (error) {
      await sendTextToLastChat(chat, `⚠️ ${caseId} 处置异常：${String(error.message || error).slice(0, 200)}`);
      summary.push(`${caseId} · 异常`);
    }
  }
  await sendTextToLastChat(
    chat,
    ["✅ **批量处置结束**", "", "**汇总**", ...summary.map((s) => `- ${s}`),
     "", "已自动关单的无需操作；仍停在非 closed 的，请到工作台看采证详情。"].join("\n")
  );
}

async function handleText(frame) {
  const text = frameText(frame);
  const key = frameKey(frame);
  const msgid = frameMessageId(frame);
  lastFrames.set(key, frame);
  lastChatKey = key;
  saveState();
  if (!text) return;
  if (msgid && seen.has(msgid)) return;
  if (msgid) seen.add(msgid);
  if (seen.size > 5000) {
    // 简单限制内存；生产可换 SQLite
    for (const id of seen) { seen.delete(id); if (seen.size <= 3000) break; }
  }

  const chattype = String((frame.body && frame.body.chattype) || "unknown");
  log(`收到消息 chat=${key} chattype=${chattype} msgid=${msgid || "-"} text=${text.slice(0, 80)}`);
  let streamReply = null;
  try {
    if (isStatusCommand(text)) {
      if (teamJob) {
        await sendTextToLastChat(key, teamJob.done
          ? `多岗协同已结束：${teamJob.caseId}`
          : `多岗协同进行中：${teamJob.caseId}\n已运行 ${Math.round((Date.now() - teamJob.startedAt) / 1000)} 秒`);
      } else {
        await sendTextToLastChat(key, "当前没有正在运行的多岗协同任务。");
      }
      return;
    }
    if (isBatchRemedyCommand(text)) {
      await runBatchRemedy(key, parseApprover(text));
      return;
    }
    if (isBatchTeamCommand(text)) {
      const onlyUnhandled = /未处理|未诊断|待处理|剩下的/.test(text);
      await runBatchTeam(key, frame, onlyUnhandled);
      return;
    }
    if (isAutoRemedyCommand(text)) {
      const explicitCase = (text.match(/([A-Za-z0-9_-]{6,})/i) || [])[1] || "";
      await runAutoRemedy(key, explicitCase);
      return;
    }
    if (isTeamCommand(text)) {
      const explicit = (text.match(/\b([0-9a-f]{6,})\b/i) || [])[1] || "";
      await startTeamJob(key, frame, lastAlert, explicit);
      return;
    }
    streamReply = makeStreamReply(frame, generateReqId("stream"));
    await streamReply.start();
    const reply = await askAIOpsStream(text, key, (delta) => streamReply.push(delta));
    await streamReply.finish(reply);
  } catch (error) {
    log("处理消息失败:", error.message);
    try {
      if (streamReply) {
        await streamReply.fail(`助手暂时不可用：${String(error.message || error).slice(0, 300)}`);
      } else {
        await wsClient.replyStream(
          frame,
          generateReqId("stream"),
          `助手暂时不可用：${String(error.message || error).slice(0, 300)}`,
          true
        );
      }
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
      markdown: { content: clipUtf8(String(text), 4000) },
    });
  }
  const frame = lastFrames.get(key) || lastFrames.get(lastChatKey);
  if (!frame) throw new Error("还没有收到过企微消息，无法确定回复会话");
  return wsClient.replyStream(frame, generateReqId("stream"), clipUtf8(String(text), 4000), true);
}

function formatAlert(alert) {
  const name = alert.alertname || alert.name || "UnknownAlert";
  const severity = alert.severity || "unknown";
  const instance = alert.instance || alert.host || "-";
  const summary = alert.summary || alert.description || "";
  return [
    `⚠️ **告警：${name}**`,
    `> ID：${alert.id || alert.fingerprint || "-"}`,
    `> 级别：${severity}`,
    `> 实例：${instance}`,
    summary ? `> 说明：${summary}` : "",
    "> 回复「诊断」或「三岗协同」对该告警诊断",
    "> 多条告警：回复「把全部告警依次诊断一下」",
    "> 诊断完成后：回复「工单自动处置，审批人 <姓名>」",
  ].filter(Boolean).join("\n").slice(0, MAX_CHARS);
}

async function pollAlerts() {
  if (!ALERT_POLL) return;
  try {
    const r = await fetch(`${BASE}/api/alerts/recent?limit=30`, { headers: headers() });
    if (!r.ok) return;
    const data = await r.json();
    const items = Array.isArray(data.items) ? data.items : [];
    const firing = items.filter((a) =>
      String(a.status || "").toLowerCase() === "firing" && !a.silenced
    );
    const ids = new Set(firing.map((a) => String(a.id || a.fingerprint || "")).filter(Boolean));
    if (alertSeen === null) {
      alertSeen = ids;
      if (firing.length) {
        lastAlert = firing[0];
        lastAlertChatKey = ALERT_CHAT_ID || lastChatKey;
        log(`告警轮询基线 ${alertSeen.size} 条；最近一条 firing 告警可用于回复诊断`);
      } else {
        log(`告警轮询基线 ${alertSeen.size} 条；之后的新 firing 告警会主动推送`);
      }
      saveState();
      return;
    }
    const fresh = firing.filter((a) => {
      const id = String(a.id || a.fingerprint || "");
      return id && !alertSeen.has(id);
    });
    for (const alert of fresh) {
      const id = String(alert.id || alert.fingerprint || "");
      alertSeen.add(id);
      lastAlert = alert;
      lastAlertChatKey = ALERT_CHAT_ID || lastChatKey;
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
    saveState();
  } catch (error) {
    log("告警轮询失败:", error.message || error);
  }
}

function startAlertPolling() {
  if (!ALERT_POLL || alertPollTimer) return;
  void pollAlerts();
  alertPollTimer = setInterval(() => { void pollAlerts(); }, Math.max(5000, ALERT_POLL_MS));
}

function formatApproval(c, full) {
  const d = (full && full.diagnosis) || {};
  const steps = ((full && full.remediation) || {}).steps || [];
  const write = steps.map((s) => String((s && s.command) || "").trim())
    .find((cmd) => /^docker\s+(restart|start|stop)\s+/.test(cmd));
  const conf = d.confidence != null ? Math.round(Number(d.confidence) * 100) + "%" : "-";
  return [
    "🔔 **工单待批准**",
    `> 工单：${c.case_id}`,
    `> 根因：${d.root_cause || "-"}（把握 ${conf}）`,
    write ? `> 建议动作：${write}` : "",
    `> 请在工作台人工审批：${WORKBENCH_URL}`,
    "> 审批人需与执行人一致；批准后平台才执行，命令成功≠业务恢复",
  ].filter(Boolean).join("\n").slice(0, MAX_CHARS);
}

async function pollApprovals() {
  if (!APPROVAL_POLL) return;
  try {
    const r = await fetch(`${BASE}/api/team/cases?limit=30`, { headers: headers() });
    if (!r.ok) return;
    const data = await r.json();
    const cases = Array.isArray(data.cases) ? data.cases : [];
    const pending = cases.filter((c) => String(c.status || "") === "awaiting_approval");
    const ids = new Set(pending.map((c) => String(c.case_id || "")).filter(Boolean));
    if (approvalSeen === null) {
      approvalSeen = ids;
      log(`待批准轮询基线 ${approvalSeen.size} 条；之后的新待批准工单会主动推送`);
      saveState();
      return;
    }
    const fresh = pending.filter((c) => {
      const id = String(c.case_id || "");
      return id && !approvalSeen.has(id);
    });
    for (const c of fresh) {
      const id = String(c.case_id || "");
      approvalSeen.add(id);
      let full = null;
      try {
        const fr = await fetch(`${BASE}/api/team/${encodeURIComponent(id)}`, { headers: headers() });
        if (fr.ok) full = await fr.json();
      } catch { /* 用列表摘要兜底 */ }
      try {
        await sendTextToLastChat(ALERT_CHAT_ID, formatApproval(c, full));
        log(`主动推送待批准工单 ${id}`);
      } catch (error) {
        log("主动推送待批准失败:", error.message || error);
      }
    }
    for (const id of [...approvalSeen]) {
      if (!ids.has(id)) approvalSeen.delete(id);
    }
    saveState();
  } catch (error) {
    log("待批准轮询失败:", error.message || error);
  }
}

function startApprovalPolling() {
  if (!APPROVAL_POLL || approvalPollTimer) return;
  void pollApprovals();
  approvalPollTimer = setInterval(() => { void pollApprovals(); }, Math.max(5000, APPROVAL_POLL_MS));
}

loadState();

const wsClient = new WSClient({
  botId: BOT_ID,
  secret: BOT_SECRET,
  reconnectInterval: 1000,
  maxReconnectAttempts: -1,
  heartbeatInterval: 30000,
});

wsClient.on("authenticated", () => {
  authenticated = true;
  log("企微长连接认证成功，等待消息");
  startAlertPolling();
  startApprovalPolling();
  if (teamJob && !teamJob.done) startTeamPolling();
});
wsClient.on("message.text", (frame) => { void handleText(frame); });
wsClient.on("event.enter_chat", (frame) => {
  wsClient.replyWelcome(frame, {
    msgtype: "text",
    text: { content: "你好，我是 AIOps 助手。可以直接问我服务器状态、告警或工单。" },
  }).catch((error) => log("欢迎语失败:", error.message));
});
wsClient.on("disconnected", (reason) => {
  authenticated = false;
  log("企微连接断开:", reason || "unknown");
  // 同一机器人只允许一个长连接；被新连接顶下线后，SDK 不会自动重连。
  // 退出进程，让 systemd Restart=always 拉起一个新的长连接。
  if (String(reason || "").includes("New connection established")) {
    log("当前实例被新连接顶下线，退出进程等待 systemd 重启");
    saveState();
    process.exit(0);
  }
});
wsClient.on("reconnecting", (attempt) => {
  authenticated = false;
  log(`企微连接重连中，第 ${attempt} 次`);
});
wsClient.on("error", (error) => {
  authenticated = false;
  log("WebSocket 错误:", error.message || error);
});

const sendServer = http.createServer((req, res) => {
  if (req.method === "GET" && req.url === "/health") {
    const healthy = authenticated;
    res.writeHead(healthy ? 200 : 503, { "Content-Type": "application/json" });
    res.end(JSON.stringify({
      ok: healthy,
      authenticated,
      uptime_s: Math.round((Date.now() - STARTED_AT) / 1000),
      last_alert_id: lastAlert ? (lastAlert.id || lastAlert.fingerprint || "") : "",
      active_case_id: teamJob && !teamJob.done ? teamJob.caseId : "",
      state_path: STATE_PATH,
    }));
    return;
  }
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
  saveState();
  authenticated = false;
  if (alertPollTimer) clearInterval(alertPollTimer);
  sendServer.close();
  wsClient.disconnect();
  process.exit(0);
});
process.on("SIGTERM", () => {
  log("收到 SIGTERM，断开企微连接");
  saveState();
  authenticated = false;
  if (alertPollTimer) clearInterval(alertPollTimer);
  sendServer.close();
  wsClient.disconnect();
  process.exit(0);
});

log(`启动企微桥接 bot=${BOT_ID.slice(0, 8)}... base=${BASE}`);
if (!SEND_TOKEN) log("警告：/send 未配置 WECOM_BOT_SEND_TOKEN，仅允许本机调用");
wsClient.connect();
