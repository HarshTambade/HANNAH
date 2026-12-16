// HANNAH Pilot as an MCP server (docs/PILOT.md, "Use Pilot from other agents").
// Runs in the desktop app's main process: Streamable HTTP on 127.0.0.1 only,
// off until the person turns it on (Settings → Pilot → MCP), a bearer token on
// every request. Each tool call is forwarded to the app page, where
// src/services/pilot/mcpBridge.ts answers it through pilotEngine(): the same
// engine, safety gate and mode as talking to Pilot. This layer adds no bypass;
// it only narrows: acting calls are marked as remote requests in the one
// permission policy (policy.mjs beginRemoteRequest), so they always ask here.
//
// JSON-RPC 2.0 by hand (initialize, notifications/initialized, ping,
// tools/list, tools/call): small enough to audit, and no SDK in the main
// process's request path. Plain Node only, so tests and the stdio launcher
// (client/scripts/hannah-pilot-mcp.mjs) can load it without Electron.
// Design follows Freefall's MCP server (MIT, see NOTICE.md).
import { createHash, randomBytes as nodeRandomBytes, timingSafeEqual } from "node:crypto";
import { promises as fsp } from "node:fs";
import http from "node:http";
import path from "node:path";

export const PILOT_MCP_DEFAULT_PORT = 8766;
export const PILOT_MCP_FILE = "pilot-mcp.json";
export const PILOT_MCP_SERVER_NAME = "hannah-pilot";
export const PILOT_MCP_VERSION = "1.0.0";
/** Newest first; an unknown requested version is answered with the newest. */
export const PILOT_MCP_PROTOCOL_VERSIONS = Object.freeze(["2025-06-18", "2025-03-26", "2024-11-05"]);
export const PILOT_MCP_LIMITS = Object.freeze({
  bodyBytes: 256 * 1024,
  requestMs: 120_000,
  inFlight: 8,
  portTries: 10,
  textChars: 2000,
  lines: 40,
  lineChars: 500,
  questions: 8,
  /** How long an acting call stays a remote request at most while its run goes on (policy.mjs caps it at 30 minutes too). */
  remoteTrackMs: 30 * 60_000,
  pollMs: 1000,
});
const MODES = ["dry-run", "background", "drive", "guide"];
const ACTIVE_STATES = new Set(["listening", "planning", "acting", "waiting-confirmation"]);
/** Tools that can act on the computer: each one is a remote request in the permission policy while it runs. */
const ACTING_TOOLS = new Set(["hannah_run_task", "hannah_act"]);
/** How long the app page may take to answer each tool (it may wait for a system dialog or a confirmation). */
const TOOL_TIMEOUT_MS = { state: 10_000, hannah_observe: 45_000, hannah_run_task: 20_000, hannah_task_status: 10_000, hannah_tasks: 10_000, hannah_act: 90_000, hannah_decide: 45_000, hannah_stop: 10_000, hannah_set_mode: 10_000 };

const modeSchema = { type: "string", enum: MODES, description: "dry-run plans and shows the target; background acts through accessibility (default); drive uses the real mouse and keyboard (needs \"Allow Drive mode\"); guide points and draws but never acts." };
const DECISION_KINDS = ["for-me", "done", "risky", "stale", "pick"];

export const PILOT_MCP_TOOLS = Object.freeze([
  {
    name: "hannah_observe",
    title: "See the screen",
    description: "The latest screen frame as an image, plus the app in front, Pilot's mode and the run in progress. May ask the person first.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: "hannah_run_task",
    title: "Start a task",
    description: "Ask HANNAH Pilot to do something on this computer, in plain words. Returns the run id at once; follow it with hannah_task_status. Sending, deleting, paying and credentials always ask the person first.",
    inputSchema: { type: "object", properties: { text: { type: "string", minLength: 1, maxLength: PILOT_MCP_LIMITS.textChars }, mode: modeSchema }, required: ["text"], additionalProperties: false },
    annotations: { destructiveHint: true, openWorldHint: true },
  },
  {
    name: "hannah_task_status",
    title: "Follow a task",
    description: "One run by id: its state, the command lines and what happened to each, and its summary or error.",
    inputSchema: { type: "object", properties: { id: { type: "string", minLength: 1, maxLength: 200 } }, required: ["id"], additionalProperties: false },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: "hannah_tasks",
    title: "Recent tasks",
    description: "The recent runs, newest last, and the one in progress.",
    inputSchema: { type: "object", properties: {}, additionalProperties: false },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: "hannah_act",
    title: "Run command lines",
    description: "Run Pilot command lines (docs/PILOT.md grammar, e.g. 'click 120 340', 'type \"hello\"', 'press cmd+t', 'press #4'), each parsed and passed through the safety gate and mode like the planner's own.",
    inputSchema: { type: "object", properties: { lines: { type: "array", minItems: 1, maxItems: PILOT_MCP_LIMITS.lines, items: { type: "string", minLength: 1, maxLength: PILOT_MCP_LIMITS.lineChars } }, mode: modeSchema }, required: ["lines"], additionalProperties: false },
    annotations: { destructiveHint: true, openWorldHint: true },
  },
  {
    name: "hannah_decide",
    title: "Quick judgments",
    description: "Bounded questions for the decision lane: for-me {transcript}, done {goal}, risky {command}, stale {plan[]}, pick {question, options[]}.",
    inputSchema: {
      type: "object",
      properties: {
        questions: {
          type: "array", minItems: 1, maxItems: PILOT_MCP_LIMITS.questions,
          items: { type: "object", properties: { kind: { type: "string", enum: DECISION_KINDS }, transcript: { type: "string" }, goal: { type: "string" }, command: { type: "string" }, plan: { type: "array", items: { type: "string" } }, question: { type: "string" }, options: { type: "array", items: { type: "string" } } }, required: ["kind"] },
        },
      },
      required: ["questions"],
      additionalProperties: false,
    },
    annotations: { readOnlyHint: true, openWorldHint: true },
  },
  {
    name: "hannah_stop",
    title: "Stop",
    description: "Stop whatever Pilot is doing now (the same as Esc twice).",
    inputSchema: { type: "object", properties: { reason: { type: "string", maxLength: 200 } }, additionalProperties: false },
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  },
  {
    name: "hannah_set_mode",
    title: "Change the mode",
    description: "Switch Pilot's mode (dry-run, background, drive, guide). Only while no task is running; drive still needs \"Allow Drive mode\" in Settings.",
    inputSchema: { type: "object", properties: { mode: modeSchema }, required: ["mode"], additionalProperties: false },
    annotations: { readOnlyHint: false, destructiveHint: false, idempotentHint: true, openWorldHint: false },
  },
]);
const TOOL_NAMES = new Set(PILOT_MCP_TOOLS.map((tool) => tool.name));

const INSTRUCTIONS = "HANNAH Pilot acts on the person's own computer screen. Start with hannah_observe, then hannah_run_task for plain-language work or hannah_act for exact command lines, and follow runs with hannah_task_status. Every action passes HANNAH's safety gate and mode: sending, deleting, paying and credentials ask the person on their screen, and calls from MCP always count as remote requests. Never claim an action happened until hannah_task_status shows it ran.";

// ---------- checks ----------

const digest = (value) => createHash("sha256").update(String(value)).digest();
/** Constant-time comparison of a presented token with the stored one (both hashed first, so lengths match). */
export function sameToken(presented, stored) {
  if (typeof presented !== "string" || typeof stored !== "string" || !presented || !stored) return false;
  return timingSafeEqual(digest(presented), digest(stored));
}

/** The token in an Authorization header, or "". */
export function bearerToken(header) {
  const match = /^Bearer[ ]+([A-Za-z0-9._~+/=-]{1,512})$/i.exec(String(header || "").trim());
  return match ? match[1] : "";
}

const LOOPBACK_NAMES = new Set(["127.0.0.1", "localhost", "[::1]"]);
/**
 * DNS-rebinding defense: a web page that points its own name at 127.0.0.1
 * sends its own name as Host. Only loopback names on our port pass.
 */
export function loopbackHost(host, port) {
  const match = /^(\[[0-9a-f:.]+\]|[^:[\]]+)(?::(\d{1,5}))?$/i.exec(String(host || "").trim());
  if (!match) return false;
  if (!LOOPBACK_NAMES.has(match[1].toLowerCase())) return false;
  return match[2] === undefined ? false : Number(match[2]) === Number(port);
}

/** Browsers send Origin; only a page served from this computer's loopback may call (and still needs the token). */
export function loopbackOrigin(origin) {
  if (origin === undefined) return true;
  try {
    const url = new URL(String(origin));
    return (url.protocol === "http:" || url.protocol === "https:") && LOOPBACK_NAMES.has(url.hostname.toLowerCase());
  } catch {
    return false;
  }
}

const isText = (value, max) => typeof value === "string" && value.trim().length > 0 && value.length <= max;
const cleanText = (value, max) => String(value ?? "").replace(/[\u0000-\u0008\u000b-\u001f\u007f]/g, "").slice(0, max);

/** Check a tool's arguments before anything reaches the app page. */
export function validateArguments(name, raw) {
  const args = raw === undefined || raw === null ? {} : raw;
  if (typeof args !== "object" || Array.isArray(args)) return { ok: false, error: "Arguments must be an object." };
  const extra = (allowed) => Object.keys(args).find((key) => !allowed.includes(key));
  const mode = (required) => {
    if (args.mode === undefined && !required) return { ok: true };
    return MODES.includes(args.mode) ? { ok: true } : { ok: false, error: `mode must be one of ${MODES.join(", ")}.` };
  };
  const unknown = (allowed) => {
    const key = extra(allowed);
    return key ? { ok: false, error: `Unknown argument "${cleanText(key, 40)}".` } : null;
  };
  switch (name) {
    case "hannah_observe":
    case "hannah_tasks":
      return unknown([]) ?? { ok: true, value: {} };
    case "hannah_run_task": {
      const bad = unknown(["text", "mode"]);
      if (bad) return bad;
      if (!isText(args.text, PILOT_MCP_LIMITS.textChars)) return { ok: false, error: `text must be 1–${PILOT_MCP_LIMITS.textChars} characters.` };
      const checked = mode(false);
      if (!checked.ok) return checked;
      return { ok: true, value: { text: cleanText(args.text, PILOT_MCP_LIMITS.textChars), ...(args.mode ? { mode: args.mode } : {}) } };
    }
    case "hannah_task_status": {
      const bad = unknown(["id"]);
      if (bad) return bad;
      if (!isText(args.id, 200)) return { ok: false, error: "id must be a run id from hannah_run_task or hannah_tasks." };
      return { ok: true, value: { id: args.id.trim() } };
    }
    case "hannah_act": {
      const bad = unknown(["lines", "mode"]);
      if (bad) return bad;
      if (!Array.isArray(args.lines) || args.lines.length < 1 || args.lines.length > PILOT_MCP_LIMITS.lines) return { ok: false, error: `lines must be a list of 1–${PILOT_MCP_LIMITS.lines} command lines.` };
      if (!args.lines.every((line) => isText(line, PILOT_MCP_LIMITS.lineChars) && !/[\r\n]/.test(line))) return { ok: false, error: `Each line must be one command of at most ${PILOT_MCP_LIMITS.lineChars} characters.` };
      const checked = mode(false);
      if (!checked.ok) return checked;
      return { ok: true, value: { lines: args.lines.map((line) => line.trim()), ...(args.mode ? { mode: args.mode } : {}) } };
    }
    case "hannah_decide": {
      const bad = unknown(["questions"]);
      if (bad) return bad;
      const questions = args.questions;
      if (!Array.isArray(questions) || questions.length < 1 || questions.length > PILOT_MCP_LIMITS.questions) return { ok: false, error: `questions must be a list of 1–${PILOT_MCP_LIMITS.questions}.` };
      const out = [];
      for (const question of questions) {
        const checked = decisionQuestion(question);
        if (!checked) return { ok: false, error: "Each question needs a kind (for-me, done, risky, stale, pick) and its field: transcript, goal, command, plan[] or question with options[]." };
        out.push(checked);
      }
      return { ok: true, value: { questions: out } };
    }
    case "hannah_stop": {
      const bad = unknown(["reason"]);
      if (bad) return bad;
      if (args.reason !== undefined && typeof args.reason !== "string") return { ok: false, error: "reason must be text." };
      return { ok: true, value: { reason: cleanText(args.reason || "Stopped by an MCP client", 200) } };
    }
    case "hannah_set_mode": {
      const bad = unknown(["mode"]);
      if (bad) return bad;
      const checked = mode(true);
      return checked.ok ? { ok: true, value: { mode: args.mode } } : checked;
    }
    default:
      return { ok: false, error: `Unknown tool "${cleanText(name, 60)}".` };
  }
}

function decisionQuestion(question) {
  if (!question || typeof question !== "object" || Array.isArray(question)) return null;
  const text = (value) => (isText(value, PILOT_MCP_LIMITS.textChars) ? cleanText(value, PILOT_MCP_LIMITS.textChars) : null);
  const list = (value, max) => (Array.isArray(value) && value.length >= 1 && value.length <= max && value.every((item) => isText(item, PILOT_MCP_LIMITS.lineChars)) ? value.map((item) => cleanText(item, PILOT_MCP_LIMITS.lineChars)) : null);
  switch (question.kind) {
    case "for-me": { const transcript = text(question.transcript); return transcript && { kind: "for-me", transcript }; }
    case "done": { const goal = text(question.goal); return goal && { kind: "done", goal }; }
    case "risky": { const command = text(question.command); return command && { kind: "risky", command }; }
    case "stale": { const plan = list(question.plan, PILOT_MCP_LIMITS.lines); return plan && { kind: "stale", plan }; }
    case "pick": { const ask = text(question.question); const options = list(question.options, 12); return ask && options && { kind: "pick", question: ask, options }; }
    default: return null;
  }
}

// ---------- results ----------

const textBlock = (text) => ({ type: "text", text });
export const toolError = (message) => ({ content: [textBlock(String(message || "HANNAH Pilot couldn't do that."))], isError: true });

/** The app page's answer as an MCP tool result: observe carries the frame as an image block. */
export function toolResult(name, value) {
  const data = value && typeof value === "object" ? value : {};
  if (name === "hannah_observe") {
    const { frame, ...rest } = data;
    const content = [];
    if (frame && typeof frame.base64 === "string" && /^image\/(png|jpeg)$/.test(frame.mediaType)) {
      content.push({ type: "image", data: frame.base64, mimeType: frame.mediaType });
      rest.frame = { width: frame.width, height: frame.height, capturedAt: frame.capturedAt };
    } else {
      rest.frame = null;
    }
    content.push(textBlock(JSON.stringify(rest)));
    return { content, structuredContent: rest };
  }
  return { content: [textBlock(JSON.stringify(data))], structuredContent: data };
}

// ---------- the app page ----------

const NOT_READY = "HANNAH Pilot isn't ready: open the HANNAH app window once (Pilot answers MCP from there), then try again.";

/**
 * Requests to the app page and their answers, by id. `send` delivers one
 * request to the page and returns false when no page is there. The page says
 * it's listening with setReady(true) (mcpBridge.ts, through the plugin).
 */
export function createPageBridge({ send, randomBytes = nodeRandomBytes } = {}) {
  const pending = new Map();
  let ready = false;
  let seq = 0;
  const failAll = (message) => {
    for (const [id, item] of pending) {
      clearTimeout(item.timer);
      item.reject(new Error(message));
      pending.delete(id);
    }
  };
  return {
    ready: () => ready,
    setReady(value) {
      ready = Boolean(value);
      if (!ready) failAll(NOT_READY);
      return { ready };
    },
    pending: () => pending.size,
    request(tool, args, timeoutMs = 10_000) {
      if (!ready) return Promise.reject(new Error(NOT_READY));
      const id = `pm-${++seq}-${randomBytes(6).toString("hex")}`;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          pending.delete(id);
          reject(new Error(`HANNAH didn't answer within ${Math.round(timeoutMs / 1000)} seconds. If a confirmation is showing on the screen, the person may still be deciding; check hannah_tasks.`));
        }, timeoutMs);
        timer.unref?.();
        pending.set(id, { resolve, reject, timer });
        let delivered = false;
        try {
          delivered = send({ id, tool, args }) !== false;
        } catch {
          delivered = false;
        }
        if (!delivered) {
          clearTimeout(timer);
          pending.delete(id);
          reject(new Error(NOT_READY));
        }
      });
    },
    /** The page's answer: { id, ok, result } or { id, ok: false, error }. */
    respond(reply = {}) {
      const item = pending.get(String(reply.id || ""));
      if (!item) return { accepted: false };
      pending.delete(String(reply.id));
      clearTimeout(item.timer);
      if (reply.ok === true) item.resolve(reply.result ?? {});
      else item.reject(new Error(cleanText(reply.error || "HANNAH Pilot couldn't do that.", 600)));
      return { accepted: true };
    },
    close: () => failAll("HANNAH is closing."),
  };
}

// ---------- the server ----------

function readBody(req, limit) {
  return new Promise((resolve, reject) => {
    const declared = Number(req.headers["content-length"]);
    if (Number.isFinite(declared) && declared > limit) {
      reject(Object.assign(new Error("too large"), { status: 413 }));
      req.resume();
      return;
    }
    const chunks = [];
    let size = 0;
    let failed = false;
    req.on("data", (chunk) => {
      if (failed) return;
      size += chunk.length;
      if (size > limit) {
        failed = true;
        reject(Object.assign(new Error("too large"), { status: 413 }));
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => { if (!failed) resolve(Buffer.concat(chunks).toString("utf8")); });
    req.on("error", (error) => { if (!failed) { failed = true; reject(error); } });
  });
}

const rpcError = (id, code, message) => ({ jsonrpc: "2.0", id: id ?? null, error: { code, message } });
const rpcResult = (id, result) => ({ jsonrpc: "2.0", id, result });
const runOf = (value) => (value && typeof value === "object" ? value.run ?? value.current ?? null : null);

/**
 * The MCP server. `bridge` is createPageBridge (or a fake in tests); `policy`
 * has beginRemoteRequest / endRemoteRequest (policy.mjs, via the desktop tools).
 */
export function createPilotMcp({ storePath, bridge, policy = null, randomBytes = nodeRandomBytes, limits = {}, host = "127.0.0.1", defaultPort = PILOT_MCP_DEFAULT_PORT, log = () => undefined } = {}) {
  if (!storePath) throw new Error("createPilotMcp needs a storePath.");
  if (!bridge) throw new Error("createPilotMcp needs a bridge to the app page.");
  const limit = { ...PILOT_MCP_LIMITS, ...limits };
  let settings = { enabled: false, port: defaultPort, token: "" };
  let server = null;
  let listeningPort = null;
  let lastError = null;
  let inFlight = 0;
  let remoteSeq = 0;
  const sockets = new Set();
  const trackers = new Set();

  async function save() {
    await fsp.mkdir(path.dirname(storePath), { recursive: true });
    const body = JSON.stringify({ enabled: settings.enabled, port: settings.port, token: settings.token, listeningPort, pid: process.pid, url: listeningPort ? `http://127.0.0.1:${listeningPort}/mcp` : null }, null, 2);
    // Readable by this user only: the token lets anyone see the screen and act through HANNAH.
    await fsp.writeFile(storePath, `${body}\n`, { mode: 0o600 });
    await fsp.chmod(storePath, 0o600).catch(() => undefined);
  }

  async function load() {
    try {
      const stored = JSON.parse(await fsp.readFile(storePath, "utf8"));
      settings = {
        enabled: stored?.enabled === true,
        port: validPort(stored?.port) ? Number(stored.port) : defaultPort,
        token: typeof stored?.token === "string" && /^[0-9a-f]{64}$/.test(stored.token) ? stored.token : "",
      };
    } catch {
      settings = { enabled: false, port: defaultPort, token: "" };
    }
    if (settings.enabled) await start().catch(() => undefined);
    return status();
  }

  const newToken = () => randomBytes(32).toString("hex");

  function status() {
    return {
      enabled: settings.enabled,
      state: server && listeningPort ? "listening" : lastError && settings.enabled ? "error" : "off",
      port: settings.port,
      listeningPort,
      url: listeningPort ? `http://127.0.0.1:${listeningPort}/mcp` : null,
      error: lastError,
      tokenSet: Boolean(settings.token),
      pageReady: bridge.ready?.() ?? null,
      configPath: storePath,
      tools: PILOT_MCP_TOOLS.map((tool) => tool.name),
    };
  }

  function listenOn(port) {
    return new Promise((resolve, reject) => {
      const candidate = http.createServer((req, res) => { void handle(req, res); });
      candidate.requestTimeout = limit.requestMs + 10_000;
      candidate.headersTimeout = 10_000;
      candidate.keepAliveTimeout = 5_000;
      candidate.maxHeadersCount = 50;
      candidate.on("connection", (socket) => { sockets.add(socket); socket.on("close", () => sockets.delete(socket)); });
      candidate.once("error", reject);
      candidate.listen({ port, host, exclusive: true }, () => {
        candidate.off("error", reject);
        candidate.on("error", (error) => { lastError = error.message; log(`Pilot MCP server error: ${error.message}`); });
        resolve(candidate);
      });
    });
  }

  async function start() {
    if (server) return status();
    if (!settings.token) settings.token = newToken();
    lastError = null;
    const first = settings.port;
    for (let attempt = 0; attempt < limit.portTries; attempt += 1) {
      const port = first === 0 ? 0 : first + attempt;
      if (port > 65535) break;
      try {
        server = await listenOn(port);
        listeningPort = server.address().port;
        break;
      } catch (error) {
        if (error?.code !== "EADDRINUSE" || first === 0) { lastError = `HANNAH couldn't open port ${port}: ${error?.message ?? error}`; break; }
      }
    }
    if (!server) lastError ??= `Ports ${first}–${first + limit.portTries - 1} are all in use. Pick another port.`;
    await save().catch((error) => { lastError ??= `HANNAH couldn't save the MCP settings: ${error.message}`; });
    if (!server) throw new Error(lastError);
    return status();
  }

  async function stop() {
    for (const tracker of trackers) tracker.cancel();
    const closing = server;
    server = null;
    listeningPort = null;
    if (closing) {
      for (const socket of sockets) socket.destroy();
      await new Promise((resolve) => closing.close(() => resolve()));
    }
    return status();
  }

  async function configure({ enabled, port } = {}) {
    if (port !== undefined) {
      if (!validPort(port)) throw new Error("The port must be a number from 1024 to 65535.");
      const changed = Number(port) !== settings.port;
      settings.port = Number(port);
      if (changed && server) await stop();
    }
    if (enabled !== undefined) settings.enabled = enabled === true;
    lastError = null;
    if (settings.enabled) {
      try {
        await start();
      } catch {
        // status() carries the reason.
      }
    } else {
      await stop();
      await save();
    }
    return status();
  }

  async function rotateToken() {
    settings.token = newToken();
    // Open connections were authenticated with the old token: close them.
    for (const socket of sockets) socket.destroy();
    await save();
    return status();
  }

  // ---------- remote requests ----------

  async function beginRemote() {
    if (!policy?.beginRemoteRequest) return null;
    const id = `pilot-mcp-${++remoteSeq}-${randomBytes(4).toString("hex")}`;
    await policy.beginRemoteRequest({ id, from: "an MCP client (HANNAH Pilot)", minutes: Math.ceil(limit.remoteTrackMs / 60_000) });
    return id;
  }
  const endRemote = (id) => (id && policy?.endRemoteRequest ? Promise.resolve(policy.endRemoteRequest({ id })).catch(() => undefined) : Promise.resolve());

  /** Keep the remote request open while the run it started is still going, then end it. */
  function trackRemote(remoteId, run) {
    if (!remoteId) return;
    if (!run?.id || !ACTIVE_STATES.has(run.state)) { void endRemote(remoteId); return; }
    const until = Date.now() + limit.remoteTrackMs;
    let timer = null;
    const tracker = {
      cancel() { clearTimeout(timer); trackers.delete(tracker); void endRemote(remoteId); },
    };
    trackers.add(tracker);
    const poll = async () => {
      if (!trackers.has(tracker)) return;
      try {
        const latest = runOf(await bridge.request("hannah_task_status", { id: run.id }, TOOL_TIMEOUT_MS.hannah_task_status));
        if (!latest || !ACTIVE_STATES.has(latest.state) || Date.now() >= until) { tracker.cancel(); return; }
      } catch {
        tracker.cancel();
        return;
      }
      timer = setTimeout(poll, limit.pollMs);
      timer.unref?.();
    };
    timer = setTimeout(poll, limit.pollMs);
    timer.unref?.();
  }

  // ---------- tools ----------

  async function callTool(name, rawArgs) {
    if (!TOOL_NAMES.has(name)) return { protocolError: rpcError(null, -32602, `Unknown tool: ${cleanText(name, 60)}`) };
    const checked = validateArguments(name, rawArgs);
    if (!checked.ok) return toolError(checked.error);
    if (inFlight >= limit.inFlight) return toolError("HANNAH Pilot is busy with other MCP calls. Try again in a moment.");
    inFlight += 1;
    let remoteId = null;
    try {
      if (name === "hannah_set_mode") {
        const current = runOf(await bridge.request("state", {}, TOOL_TIMEOUT_MS.state));
        if (current && ACTIVE_STATES.has(current.state)) return toolError(`Pilot is running a task (${current.id}); the mode can change only while it's idle. Stop it first (hannah_stop) or wait.`);
      }
      if (ACTING_TOOLS.has(name)) {
        try {
          remoteId = await beginRemote();
        } catch (error) {
          return toolError(`HANNAH couldn't mark this as a request from another program, so it won't act: ${error?.message ?? error}`);
        }
      }
      const value = await bridge.request(name, checked.value, TOOL_TIMEOUT_MS[name] ?? 10_000);
      if (remoteId) { trackRemote(remoteId, runOf(value)); remoteId = null; }
      return toolResult(name, value);
    } catch (error) {
      return toolError(error?.message ?? error);
    } finally {
      if (remoteId) void endRemote(remoteId);
      inFlight -= 1;
    }
  }

  async function dispatch(message) {
    const { id, method, params } = message;
    switch (method) {
      case "initialize": {
        const requested = typeof params?.protocolVersion === "string" ? params.protocolVersion : "";
        return rpcResult(id, {
          protocolVersion: PILOT_MCP_PROTOCOL_VERSIONS.includes(requested) ? requested : PILOT_MCP_PROTOCOL_VERSIONS[0],
          capabilities: { tools: { listChanged: false } },
          serverInfo: { name: PILOT_MCP_SERVER_NAME, title: "HANNAH Pilot", version: PILOT_MCP_VERSION },
          instructions: INSTRUCTIONS,
        });
      }
      case "ping":
        return rpcResult(id, {});
      case "tools/list":
        return rpcResult(id, { tools: PILOT_MCP_TOOLS });
      case "tools/call": {
        if (!params || typeof params.name !== "string") return rpcError(id, -32602, "tools/call needs a tool name.");
        const result = await callTool(params.name, params.arguments);
        if (result.protocolError) return { ...result.protocolError, id };
        return rpcResult(id, result);
      }
      default:
        return rpcError(id, -32601, `Method not found: ${cleanText(method, 60)}`);
    }
  }

  function send(res, status, body, headers = {}) {
    if (res.headersSent || res.destroyed) return;
    const text = body === null ? "" : JSON.stringify(body);
    res.writeHead(status, { "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", ...(body === null ? {} : { "Content-Type": "application/json" }), ...headers });
    res.end(text);
  }

  async function handle(req, res) {
    try {
      // Host first: a rebinding page must not even learn whether the token is right.
      if (!loopbackHost(req.headers.host, listeningPort)) return send(res, 403, { error: "This server only answers on 127.0.0.1." });
      if (!loopbackOrigin(req.headers.origin)) return send(res, 403, { error: "Requests from web pages aren't allowed." });
      const url = new URL(req.url || "/", "http://127.0.0.1");
      if (url.pathname !== "/mcp") return send(res, 404, { error: "Not found. The MCP endpoint is /mcp." });
      if (!sameToken(bearerToken(req.headers.authorization), settings.token)) {
        return send(res, 401, { error: "A valid bearer token is required (Settings → Pilot → MCP)." }, { "WWW-Authenticate": "Bearer" });
      }
      if (req.method !== "POST") return send(res, 405, { error: "Use POST." }, { Allow: "POST" });
      if (!/^application\/json\b/i.test(String(req.headers["content-type"] || ""))) return send(res, 415, { error: "Send application/json." });
      const version = req.headers["mcp-protocol-version"];
      if (version !== undefined && !PILOT_MCP_PROTOCOL_VERSIONS.includes(String(version))) return send(res, 400, rpcError(null, -32600, `Unsupported MCP-Protocol-Version: ${cleanText(version, 40)}`));
      let raw;
      try {
        raw = await readBody(req, limit.bodyBytes);
      } catch (error) {
        if (error?.status === 413) return send(res, 413, rpcError(null, -32600, `The request is larger than ${limit.bodyBytes} bytes.`), { Connection: "close" });
        throw error;
      }
      let message;
      try {
        message = JSON.parse(raw);
      } catch {
        return send(res, 400, rpcError(null, -32700, "Parse error."));
      }
      if (Array.isArray(message)) return send(res, 400, rpcError(null, -32600, "Batches aren't supported."));
      if (!message || typeof message !== "object" || message.jsonrpc !== "2.0" || typeof message.method !== "string") {
        if (message && typeof message === "object" && message.jsonrpc === "2.0" && ("result" in message || "error" in message)) return send(res, 202, null);
        return send(res, 400, rpcError(message?.id, -32600, "Invalid JSON-RPC request."));
      }
      const isNotification = !("id" in message) || message.id === null;
      if (isNotification) return send(res, 202, null);
      if (typeof message.id !== "string" && typeof message.id !== "number") return send(res, 400, rpcError(null, -32600, "Invalid request id."));
      let timer;
      const timeout = new Promise((resolve) => {
        timer = setTimeout(() => resolve(rpcResult(message.id, toolError(`HANNAH Pilot didn't finish within ${Math.round(limit.requestMs / 1000)} seconds. Check hannah_tasks.`))), limit.requestMs);
        timer.unref?.();
      });
      const answer = await Promise.race([dispatch(message), timeout]).finally(() => clearTimeout(timer));
      return send(res, 200, answer);
    } catch (error) {
      log(`Pilot MCP request failed: ${error?.message ?? error}`);
      return send(res, 500, rpcError(null, -32603, "Internal error."));
    }
  }

  return {
    load,
    start,
    stop,
    configure,
    rotateToken,
    status,
    /** The token, for Settings (show / copy). Never logged. */
    token: () => ({ token: settings.token }),
    /** One JSON-RPC message, as the HTTP handler would answer it (tests, the stdio launcher's own checks). */
    dispatch,
    close: async () => { bridge.close?.(); await stop(); },
  };
}

function validPort(value) {
  const port = Number(value);
  return Number.isInteger(port) && port >= 1024 && port <= 65535;
}
