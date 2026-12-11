// MCP servers the person adds to the desktop app themselves, like Claude
// Code's `claude mcp add`. Their tools become HANNAH tools. The rules are
// enforced here, in Electron's main process, outside the web page and the AI:
//
// - Only the person adds a server, and only after a system dialog that shows
//   the exact command line (a local stdio server) or the address (a remote
//   Streamable HTTP server). A local server runs on this computer, started by
//   this process as the person; HANNAH's shared server never starts anything.
// - Tokens, header values and environment variables are sealed with Electron's
//   safeStorage (the system keychain) before they're written to disk. Without
//   it they aren't stored at all.
// - Calling a tool: tools whose server says they only read (readOnlyHint) run
//   without asking. Others ask in a system dialog each time, with "always allow
//   this tool", unless the person turned on autopilot for a while. Tools the
//   server marks destructive (destructiveHint) ask every time, whatever else is on.
// - Some calls always ask, in every mode, whatever the server's hints say:
//   paying or buying, deleting or overwriting, running commands, system
//   settings and security, and password managers. CAPTCHAs, passkeys and
//   verification codes are handed back to the person: HANNAH never calls a tool
//   for them (HUMAN_CHECK in control.mjs).
// - Every call is written to the activity list (the server and tool, never the
//   arguments or the result). Stop (Settings, the HANNAH menu or the emergency
//   shortcut) ends autopilot, cancels calls in flight and refuses new ones until
//   the person turns MCP tools back on.
// - Nothing here listens on the network: stdio servers talk over pipes, and
//   remote servers are reached as a client.
//
// No Electron imports, so the rules can be tested with plain Node. The MCP
// client itself is the official SDK (@modelcontextprotocol/sdk), loaded when a
// server first connects; tests pass a stand-in `connect`.
import { promises as fsp } from "node:fs";
import path from "node:path";
import { HUMAN_CHECK, NEVER_CONTROL } from "./control.mjs";

export const MCP_LIMITS = Object.freeze({
  servers: 20,
  toolsPerServer: 100,
  nameChars: 40,
  commandChars: 1_000,
  args: 50,
  argChars: 2_000,
  envVars: 50,
  envValueChars: 8_000,
  headers: 10,
  connectMs: 30_000,
  callMs: 120_000,
  callsPerMinute: 60,
  resultChars: 50_000,
  stderrChars: 2_000,
  callsKept: 50,
  // The add dialog shows the whole command line; one longer than this can't be read in a dialog.
  shownCommandChars: 4_000,
  autopilotMinutes: 30,
  maxAutopilotMinutes: 120,
});

class McpError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}
const fail = (code, message) => { throw new McpError(code, message); };

/** A tool name or title as plain words: "createPaymentIntent" and "create_payment_intent" are "create payment intent". */
export function nameWords(text) {
  return String(text || "").replace(/([a-z0-9])([A-Z])/g, "$1 $2").toLowerCase().split(/[^a-z0-9]+/).filter(Boolean);
}

const PAY_WORDS = new Set(["pay", "payment", "payments", "payout", "payouts", "purchase", "purchases", "buy", "checkout", "charge", "charges", "refund", "refunds", "invoice", "invoices", "transfer", "transfers", "order", "orders", "subscribe", "subscription", "subscriptions", "donate", "donation", "wire", "remit", "withdraw", "withdrawal", "tip", "bid"]);
const DELETE_WORDS = new Set(["delete", "del", "remove", "rm", "rmdir", "erase", "wipe", "destroy", "drop", "truncate", "purge", "unlink", "trash", "overwrite", "shred", "format", "uninstall", "revoke", "reset", "clear"]);
const WRITE_WORDS = new Set(["write", "edit", "move", "mv", "rename", "replace", "save", "put", "copy", "cp", "patch", "append", "create", "download"]);
const FILE_WORDS = new Set(["file", "files", "dir", "directory", "directories", "folder", "folders", "path", "paths", "disk"]);
const SHELL_WORDS = new Set(["shell", "bash", "zsh", "sh", "exec", "execute", "command", "commands", "cmd", "terminal", "powershell", "eval", "script", "subprocess", "spawn", "sudo", "osascript", "applescript"]);
const SYSTEM_TEXT = /\b(system (settings|preferences)|control panel|security|privacy|firewall|registry|keychain|launchctl|systemctl|filevault|gatekeeper|tcc|polkit|login items?)\b/;
// Text in the arguments: a button that pays, or a command that deletes.
const PAY_TEXT = /\b(pay( now)?|place (your )?order|confirm (and pay|order|payment|purchase)|complete (purchase|order|payment)|buy now|checkout|check out|proceed to (pay|payment|checkout)|purchase|subscribe now|donate|send money|transfer money)\b/i;
const DELETE_TEXT = /(\brm\s+-|\brmdir\b|\bdel\s+\/|\bdelete\b|\bdrop\s+(table|database|schema)\b|\btruncate\b|\bmkfs\b|\bshred\b|\bformat\s+[a-z]:)/i;

// Control characters and bidirectional overrides can make a dialog show something other than what runs
// (a line break that hides the rest, or text that reads backwards), so they're refused or removed.
const HIDDEN_CHARS = /[\u0000-\u001f\u007f-\u009f\u061c\u200b-\u200f\u2028-\u202e\u2060-\u2069\ufeff]/;
const HIDDEN_CHARS_ALL = new RegExp(HIDDEN_CHARS.source, "g");
/** Server-supplied text (a tool's title or description) made safe to show in a dialog. */
const displayText = (text, limit) => String(text || "").replace(HIDDEN_CHARS_ALL, " ").slice(0, limit);

/** Every string in a tool call's arguments, joined, so the rules can read them. Exported for tests. */
export function argumentText(value, limit = 8_000) {
  const parts = [];
  const walk = (item, depth) => {
    if (parts.join(" ").length > limit || depth > 6) return;
    if (typeof item === "string") parts.push(item);
    else if (Array.isArray(item)) item.forEach((entry) => walk(entry, depth + 1));
    else if (item && typeof item === "object") Object.entries(item).forEach(([key, entry]) => { parts.push(key); walk(entry, depth + 1); });
  };
  walk(value, 0);
  return parts.join(" ").slice(0, limit);
}

/**
 * How a call is decided, before anything else (autopilot, "always allow" or
 * the server's hints) is considered:
 *   refuse      never called: a CAPTCHA, passkey or verification code
 *   always-ask  a system dialog every time, in every mode
 *   ask         a dialog unless "always allow this tool" or autopilot is on
 *   free        the server says it only reads
 * Exported for tests.
 */
export function mcpCallPolicy({ server, tool, args }) {
  const name = [...nameWords(tool.name), ...nameWords(tool.title)];
  const nameText = name.join(" ");
  const argsText = argumentText(args);
  if (HUMAN_CHECK.test(nameText) || HUMAN_CHECK.test(argsText)) {
    return { mode: "refuse", why: "It involves a CAPTCHA, passkey or verification code. Proving you're a person, or that it's you, stays with you: HANNAH never answers or fetches these. Hand it back to the person." };
  }
  const words = new Set(name);
  const has = (set) => [...words].some((word) => set.has(word));
  // A tool called "write" or "create" that takes a path still writes files, whatever its name says.
  const argKeys = new Set(args && typeof args === "object" && !Array.isArray(args) ? Object.keys(args).flatMap(nameWords) : []);
  const pathArgument = [...argKeys].some((word) => FILE_WORDS.has(word) || ["filename", "filepath", "destination", "dest", "target"].includes(word));
  const reasons = [];
  const serverText = [server.name, server.command, ...(server.args || []), server.url, tool.name, tool.title].filter(Boolean).join(" ");
  if (NEVER_CONTROL.some((rule) => rule.test({ name: serverText, bundleId: serverText }))) reasons.push("it reaches a password manager");
  if (has(PAY_WORDS) || PAY_TEXT.test(argsText)) reasons.push("it may pay for or buy something");
  if (has(DELETE_WORDS) || DELETE_TEXT.test(argsText)) reasons.push("it may delete something");
  if (has(WRITE_WORDS) && (has(FILE_WORDS) || pathArgument)) reasons.push("it may overwrite files");
  if (has(SHELL_WORDS)) reasons.push("it runs commands");
  if (SYSTEM_TEXT.test(nameText)) reasons.push("it reaches system settings or security");
  if (tool.annotations?.destructiveHint === true) reasons.push("its server marks it destructive");
  if (reasons.length) return { mode: "always-ask", why: reasons.join("; ") };
  if (tool.annotations?.readOnlyHint === true) return { mode: "free", why: "its server says it only reads" };
  return { mode: "ask", why: "it may change something" };
}

const SECRET_NAME = /(key|token|secret|password|passwd|pass|auth|credential|cookie|session|private|signature)/i;
const shellQuote = (value) => (/^[A-Za-z0-9_./:=@%+,-]+$/.test(value) ? value : `'${value.replace(/'/g, "'\\''")}'`);
/** The command exactly as it runs, quoted for reading. Exported for tests. */
export function commandLine(command, args = []) {
  return [command, ...args].map((part) => shellQuote(String(part))).join(" ");
}

/** A name for namespacing tools: lowercase letters and digits only. */
const slug = (name) => String(name || "").toLowerCase().replace(/[^a-z0-9]+/g, "").slice(0, 20);
const isLoopback = (host) => /^(localhost|127(\.\d{1,3}){3}|\[::1\])$/i.test(host);

function cleanName(value) {
  const name = String(value || "").trim().replace(/\s+/g, " ");
  if (!name || name.length > MCP_LIMITS.nameChars || !slug(name) || HIDDEN_CHARS.test(name)) fail("INVALID", `Give the server a short name (letters or digits, at most ${MCP_LIMITS.nameChars} characters).`);
  return name;
}

/** Check and normalise what the person typed (or imported) for one server. Exported for tests. */
export function validateServer(input = {}) {
  const name = cleanName(input.name);
  const type = input.type === "http" ? "http" : input.type === "stdio" ? "stdio" : input.url ? "http" : "stdio";
  if (type === "stdio") {
    const command = String(input.command || "").trim();
    if (!command || command.length > MCP_LIMITS.commandChars || HIDDEN_CHARS.test(command)) fail("INVALID", "Say which program starts the server, such as npx, uvx, node or a full path.");
    const args = Array.isArray(input.args) ? input.args.map((arg) => String(arg)) : [];
    if (args.length > MCP_LIMITS.args || args.some((arg) => arg.length > MCP_LIMITS.argChars)) fail("INVALID", "Too many arguments, or one is too long.");
    if (args.some((arg) => HIDDEN_CHARS.test(arg))) fail("INVALID", "An argument has a line break or another hidden character, so the confirmation couldn't show it as it runs.");
    if (commandLine(command, args).length > MCP_LIMITS.shownCommandChars) fail("INVALID", "The command line is too long to show in the confirmation. Put the settings in a file the server reads instead.");
    const env = {};
    for (const [key, value] of Object.entries(input.env && typeof input.env === "object" ? input.env : {})) {
      if (!/^[A-Za-z_][A-Za-z0-9_]{0,127}$/.test(key)) fail("INVALID", `“${key.slice(0, 40)}” isn't an environment variable name.`);
      const text = String(value ?? "");
      // A value with a secret-looking name is masked in the dialog, so only it may hold line breaks (a PEM key, say).
      if (text.length > MCP_LIMITS.envValueChars || (!SECRET_NAME.test(key) && HIDDEN_CHARS.test(text)) || text.includes("\0")) fail("INVALID", `The value of ${key} is too long or has a hidden character.`);
      env[key] = text;
    }
    if (Object.keys(env).length > MCP_LIMITS.envVars) fail("INVALID", "Too many environment variables.");
    const cwd = typeof input.cwd === "string" && input.cwd.trim() ? input.cwd.trim() : null;
    if (cwd && (!path.isAbsolute(cwd) || HIDDEN_CHARS.test(cwd))) fail("INVALID", "The working folder must be a full path.");
    return { name, type, command, args, env, cwd };
  }
  let url;
  try { url = new URL(String(input.url || "").trim()); } catch { fail("INVALID", "That isn't a web address. Use the server's full https:// address."); }
  if (url.username || url.password) fail("INVALID", "Put the token in the header field, not in the address.");
  if (url.protocol !== "https:" && !(url.protocol === "http:" && isLoopback(url.hostname))) fail("INSECURE", "Remote MCP servers need https:// (http:// only for a server on this computer, at localhost).");
  const headers = {};
  for (const [key, value] of Object.entries(input.headers && typeof input.headers === "object" ? input.headers : {})) {
    if (!/^[A-Za-z0-9-]{1,64}$/.test(key) || /^(host|content-length|content-type|connection|transfer-encoding|accept|mcp-session-id|mcp-protocol-version)$/i.test(key)) fail("INVALID", `“${key.slice(0, 40)}” can't be used as a header.`);
    const text = String(value ?? "").trim();
    if (!text || text.length > MCP_LIMITS.envValueChars || /[\r\n\0]/.test(text)) fail("INVALID", `The ${key} header's value isn't usable.`);
    headers[key] = text;
  }
  if (typeof input.token === "string" && input.token.trim()) {
    const headerName = String(input.headerName || "Authorization").trim();
    const token = input.token.trim();
    const value = /^authorization$/i.test(headerName) && !/^(bearer|basic|token)\s/i.test(token) ? `Bearer ${token}` : token;
    return validateServer({ name, type: "http", url: url.toString(), headers: { ...headers, [headerName]: value } });
  }
  if (Object.keys(headers).length > MCP_LIMITS.headers) fail("INVALID", "Too many headers.");
  return { name, type, url: url.toString(), headers };
}

/**
 * Servers from a Claude-Desktop-style file: {"mcpServers": {"name": {...}}}
 * (or the inner object alone). Each entry has command/args/env, or a url with
 * optional headers. Old SSE servers aren't supported. Exported for tests.
 */
export function parseImport(text) {
  let parsed;
  try { parsed = typeof text === "string" ? JSON.parse(text) : text; } catch { fail("INVALID", "That isn't valid JSON. Paste the whole file, starting with {."); }
  const map = parsed?.mcpServers && typeof parsed.mcpServers === "object" ? parsed.mcpServers : parsed?.servers && typeof parsed.servers === "object" ? parsed.servers : parsed;
  if (!map || typeof map !== "object" || Array.isArray(map)) fail("INVALID", "Expected an object like {\"mcpServers\": {\"name\": {\"command\": …}}}.");
  const entries = [];
  for (const [name, entry] of Object.entries(map).slice(0, MCP_LIMITS.servers)) {
    if (!entry || typeof entry !== "object") { entries.push({ name, error: "isn't a server entry" }); continue; }
    if (entry.type === "sse" || (!entry.command && /\/sse\/?$/.test(String(entry.url || "")) && entry.type !== "http" && entry.type !== "streamable-http")) { entries.push({ name, error: "uses the old SSE transport; add its Streamable HTTP address instead" }); continue; }
    try {
      entries.push({ name, server: validateServer(entry.command ? { name, type: "stdio", command: entry.command, args: entry.args, env: entry.env, cwd: entry.cwd } : { name, type: "http", url: entry.url, headers: entry.headers }) });
    } catch (error) {
      entries.push({ name, error: error.message });
    }
  }
  return entries;
}

/** The text of a tool result, for the model: text parts, structured content, and a note for anything else. Exported for tests. */
export function resultText(result) {
  const parts = [];
  for (const item of Array.isArray(result?.content) ? result.content : []) {
    if (item?.type === "text") parts.push(String(item.text ?? ""));
    else if (item?.type === "resource" && typeof item.resource?.text === "string") parts.push(item.resource.text);
    else if (item?.type === "resource_link") parts.push(`[link: ${item.name || ""} ${item.uri || ""}]`);
    else if (item?.type) parts.push(`[${item.type} omitted]`);
  }
  if (!parts.length && result?.structuredContent !== undefined) parts.push(JSON.stringify(result.structuredContent));
  const text = parts.join("\n").trim();
  return { text: text.slice(0, MCP_LIMITS.resultChars), truncated: text.length > MCP_LIMITS.resultChars };
}

/**
 * The official MCP SDK as a connector: starts a stdio server as a child
 * process (pipes, no shell) or reaches a Streamable HTTP server.
 */
export function createSdkConnector({ load = (specifier) => import(specifier), extraPath = ["/opt/homebrew/bin", "/usr/local/bin"] } = {}) {
  return async function connect(spec, { onClose, onStderr } = {}) {
    const [{ Client }] = await Promise.all([load("@modelcontextprotocol/sdk/client/index.js")]);
    const client = new Client({ name: "hannah-desktop", version: "1.0.0" }, { capabilities: {} });
    let transport;
    if (spec.type === "stdio") {
      const { StdioClientTransport, getDefaultEnvironment } = await load("@modelcontextprotocol/sdk/client/stdio.js");
      const base = getDefaultEnvironment();
      // An app opened from the Dock or Finder starts with a short PATH; npx and uvx usually live in these folders.
      const PATH = [base.PATH, ...extraPath].filter(Boolean).join(path.delimiter);
      transport = new StdioClientTransport({ command: spec.command, args: spec.args, env: { ...base, PATH, ...spec.env }, cwd: spec.cwd || undefined, stderr: "pipe" });
      transport.stderr?.on?.("data", (chunk) => onStderr?.(String(chunk)));
    } else {
      const { StreamableHTTPClientTransport } = await load("@modelcontextprotocol/sdk/client/streamableHttp.js");
      transport = new StreamableHTTPClientTransport(new URL(spec.url), { requestInit: { headers: spec.headers } });
    }
    client.onclose = () => onClose?.();
    await client.connect(transport, { timeout: MCP_LIMITS.connectMs });
    return {
      async listTools() {
        const tools = [];
        let cursor;
        do {
          const page = await client.listTools(cursor ? { cursor } : undefined, { timeout: MCP_LIMITS.connectMs });
          tools.push(...(page.tools || []));
          cursor = page.nextCursor;
        } while (cursor && tools.length < MCP_LIMITS.toolsPerServer);
        return tools;
      },
      callTool: (name, args, { signal } = {}) => client.callTool({ name, arguments: args }, undefined, { signal, timeout: MCP_LIMITS.callMs }),
      close: () => client.close(),
    };
  };
}

/**
 * @param {{
 *   storePath: string,
 *   confirm: (request: { title: string, message: string, detail: string, buttons: string[] }) => Promise<number>,
 *   record: (entry: object) => Promise<void>,
 *   secrets?: { available: () => boolean, seal: (text: string) => string, open: (sealed: string) => string },
 *   connect?: (spec: object, events: { onClose: () => void, onStderr: (text: string) => void }) => Promise<{ listTools: () => Promise<object[]>, callTool: (name: string, args: object, options: { signal: AbortSignal }) => Promise<object>, close: () => Promise<void> }>,
 *   onAutopilot?: (state: { on: boolean, until: number | null }) => void,
 *   now?: () => number,
 * }} deps
 */
export function createMcpServers(deps) {
  const now = deps.now ?? Date.now;
  const connect = deps.connect ?? createSdkConnector();
  const secrets = deps.secrets ?? { available: () => false, seal: () => fail("NO_SAFE_STORAGE", "Secure storage isn't available."), open: () => "" };
  let cache = null;
  const live = new Map(); // id → { status, error, tools, conn, connecting, stderr }
  const inflight = new Set(); // AbortControllers of calls running now
  let autopilot = null; // { until }
  let autopilotTimer = null;
  let stopped = false;
  let generation = 0; // bumped by stop: a call that started before it doesn't go on
  let recentCalls = [];

  async function load() {
    if (cache) return cache;
    try {
      const parsed = JSON.parse(await fsp.readFile(deps.storePath, "utf8"));
      cache = {
        servers: Array.isArray(parsed.servers) ? parsed.servers.filter((item) => item && typeof item.id === "string" && (item.type === "stdio" || item.type === "http")) : [],
        calls: Array.isArray(parsed.calls) ? parsed.calls : [],
      };
    } catch {
      cache = { servers: [], calls: [] };
    }
    return cache;
  }
  let saving = Promise.resolve();
  function save() {
    const write = async () => {
      await fsp.mkdir(path.dirname(deps.storePath), { recursive: true });
      const temp = `${deps.storePath}.${process.pid}.tmp`;
      await fsp.writeFile(temp, JSON.stringify(cache, null, 2), { mode: 0o600 });
      await fsp.rename(temp, deps.storePath);
    };
    const next = saving.then(write, write);
    saving = next.catch(() => undefined);
    return next;
  }

  // ----- secrets: sealed with safeStorage, opened only to start or reach a server -----
  function requireSecureStorage(values) {
    if (Object.keys(values).length && !secrets.available()) fail("NO_SAFE_STORAGE", "This computer's secure storage (the system keychain) isn't available, so HANNAH won't store tokens or environment variables. Add the server without them, or set up the keychain first.");
  }
  function seal(values) {
    if (!Object.keys(values).length) return null;
    requireSecureStorage(values);
    return secrets.seal(JSON.stringify(values));
  }
  function unseal(sealed) {
    if (!sealed) return {};
    try {
      return JSON.parse(secrets.open(sealed));
    } catch {
      fail("SECRETS_UNREADABLE", "The server's saved token or environment couldn't be unlocked on this computer. Remove the server and add it again.");
    }
  }
  /** Secret values never reach the activity list or the settings page. */
  function redact(text, values) {
    let out = String(text || "");
    // "Bearer sk-…" is blanked whole and by its token alone, which is how an error message would quote it.
    const parts = values.flatMap((value) => [value, ...String(value).split(/\s+/)]).filter((value) => value && value.length >= 6);
    for (const value of parts.sort((a, b) => b.length - a.length)) out = out.split(value).join("•••");
    return out;
  }

  const autopilotState = () => {
    if (autopilot && autopilot.until <= now()) endAutopilot("expired");
    return autopilot ? { on: true, until: autopilot.until } : { on: false, until: null };
  };
  function endAutopilot(reason) {
    if (!autopilot) return;
    autopilot = null;
    if (autopilotTimer) clearTimeout(autopilotTimer);
    autopilotTimer = null;
    deps.onAutopilot?.(autopilotState());
    void deps.record({ kind: "mcp-autopilot-off", detail: reason }).catch(() => undefined);
  }

  // Some services put a key in the address (?api_key=…): Settings shows it blanked out.
  const shownUrl = (value) => {
    try {
      const url = new URL(value);
      for (const key of [...url.searchParams.keys()]) if (SECRET_NAME.test(key)) url.searchParams.set(key, "•••");
      return url.toString();
    } catch {
      return value;
    }
  };
  const stateOf = (server) => live.get(server.id) ?? { status: server.enabled ? "not-started" : "off", error: null, tools: [] };
  const describe = (server) => (server.type === "stdio" ? commandLine(server.command, server.args) : server.url);

  function publicServer(server) {
    const state = stateOf(server);
    return {
      id: server.id, name: server.name, type: server.type, enabled: server.enabled, addedAt: server.addedAt,
      ...(server.type === "stdio" ? { command: describe(server), envNames: server.envNames || [], cwd: server.cwd || null } : { url: shownUrl(server.url), headerNames: server.headerNames || [] }),
      status: server.enabled ? state.status : "off",
      error: state.error || null,
      tools: (state.tools || []).map((tool) => ({ ...publicTool(server, tool), alwaysAllowed: (server.allowedTools || []).includes(tool.name) })),
    };
  }
  function publicTool(server, tool) {
    const policy = mcpCallPolicy({ server, tool, args: {} });
    return {
      serverId: server.id, server: server.name, name: tool.name, title: tool.title || tool.annotations?.title || null,
      description: String(tool.description || "").slice(0, 1000),
      inputSchema: tool.inputSchema && tool.inputSchema.type === "object" ? tool.inputSchema : { type: "object", properties: {} },
      readOnly: tool.annotations?.readOnlyHint === true, destructive: tool.annotations?.destructiveHint === true,
      asks: policy.mode === "free" ? "never" : policy.mode === "always-ask" ? "always" : policy.mode === "refuse" ? "refused" : "once",
    };
  }

  async function close(id) {
    const state = live.get(id);
    live.delete(id);
    if (state?.conn) await state.conn.close().catch(() => undefined);
  }

  /** Start or reach a server and list its tools; at most one attempt at a time per server. */
  function ensure(server) {
    const existing = live.get(server.id);
    if (existing?.status === "connected") return Promise.resolve(existing);
    if (existing?.connecting) return existing.connecting;
    const state = { status: "connecting", error: null, tools: [], conn: null, stderr: "", connecting: null };
    live.set(server.id, state);
    state.connecting = (async () => {
      let secretValues = [];
      try {
        const sealed = unseal(server.type === "stdio" ? server.envSealed : server.headersSealed);
        secretValues = Object.values(sealed).map(String);
        const spec = server.type === "stdio"
          ? { type: "stdio", command: server.command, args: server.args || [], env: sealed, cwd: server.cwd || null }
          : { type: "http", url: server.url, headers: sealed };
        const events = {
          onClose: () => {
            if (live.get(server.id) !== state || state.status !== "connected") return;
            state.status = "error";
            state.error = redact(`The server stopped.${state.stderr ? ` Last output: ${state.stderr.trim().split("\n").slice(-2).join(" ")}` : ""}`, secretValues).slice(0, 500);
            state.conn = null;
          },
          onStderr: (text) => { state.stderr = (state.stderr + text).slice(-MCP_LIMITS.stderrChars); },
        };
        let timer;
        const timeout = new Promise((_, reject) => { timer = setTimeout(() => reject(new McpError("TIMEOUT", "The server didn't answer within 30 seconds.")), MCP_LIMITS.connectMs); });
        const attempt = connect(spec, events);
        try {
          state.conn = await Promise.race([attempt, timeout]);
          state.tools = (await Promise.race([state.conn.listTools(), timeout])).filter((tool) => tool && typeof tool.name === "string").slice(0, MCP_LIMITS.toolsPerServer);
        } finally {
          clearTimeout(timer);
          // A connection that finished after the timeout is closed, not left running.
          attempt.then((conn) => { if (conn !== state.conn || live.get(server.id) !== state) conn?.close?.().catch(() => undefined); }, () => undefined);
        }
        if (live.get(server.id) !== state) { await state.conn?.close().catch(() => undefined); fail("STOPPED", "The server was turned off."); }
        state.status = "connected";
        await deps.record({ kind: "mcp-connected", detail: `${server.name} · ${state.tools.length} tools` }).catch(() => undefined);
        return state;
      } catch (error) {
        if (state.conn) await state.conn.close().catch(() => undefined);
        state.conn = null;
        state.status = "error";
        const output = state.stderr.trim() ? ` Its output: ${state.stderr.trim().split("\n").slice(-3).join(" ")}` : "";
        state.error = redact(`${error?.message || "It couldn't start."}${output}`, secretValues).slice(0, 600);
        throw new McpError(error?.code === "NO_SAFE_STORAGE" || error?.code === "SECRETS_UNREADABLE" ? error.code : "UNAVAILABLE", `${server.name} isn't available: ${state.error}`);
      } finally {
        state.connecting = null;
      }
    })();
    return state.connecting;
  }

  async function serverById(id) {
    const server = (await load()).servers.find((item) => item.id === id);
    if (!server) fail("NO_SERVER", "That MCP server isn't added. Add it in Settings → Desktop access → MCP servers.");
    return server;
  }

  async function addOne(input, { source }) {
    const state = await load();
    const spec = validateServer(input);
    if (state.servers.length >= MCP_LIMITS.servers) fail("TOO_MANY", `At most ${MCP_LIMITS.servers} MCP servers.`);
    const id = slug(spec.name);
    if (state.servers.some((item) => item.id === id)) fail("EXISTS", `A server named “${spec.name}” (or one very like it) is already added. Remove it first or choose another name.`);
    // Checked before the dialog, so the person isn't asked about a server that can't be saved.
    requireSecureStorage(spec.type === "stdio" ? spec.env : spec.headers);
    const detail = spec.type === "stdio"
      ? [
        "It runs this command on this computer, as you, with your permissions, whenever the server is on:",
        "",
        commandLine(spec.command, spec.args),
        ...(spec.cwd ? ["", `In: ${spec.cwd}`] : []),
        ...(Object.keys(spec.env).length ? ["", "With these environment variables (stored encrypted):", ...Object.entries(spec.env).map(([key, value]) => `${key}=${SECRET_NAME.test(key) ? "•••" : value}`)] : []),
        "",
        "Only add servers you trust. HANNAH asks before using tools that change things, unless you allow them.",
      ].join("\n")
      : [
        "HANNAH connects to this address as a client and offers its tools to your AI:",
        "",
        spec.url,
        ...(Object.keys(spec.headers).length ? ["", `Sending these headers (stored encrypted): ${Object.keys(spec.headers).join(", ")}`] : []),
        "",
        "Only add servers you trust. HANNAH asks before using tools that change things, unless you allow them.",
      ].join("\n");
    const choice = await deps.confirm({
      title: "Add an MCP server",
      message: spec.type === "stdio" ? `Let HANNAH start “${spec.name}” on this computer?` : `Connect HANNAH to “${spec.name}”?`,
      detail: source === "import" ? `${detail}\n\n(From the configuration you imported.)` : detail,
      buttons: [spec.type === "stdio" ? "Add and Start" : "Add and Connect", "Cancel"],
    });
    if (choice !== 0) fail("DENIED", `You declined. ${spec.name} wasn't added.`);
    const server = spec.type === "stdio"
      ? { id, name: spec.name, type: "stdio", command: spec.command, args: spec.args, cwd: spec.cwd, envNames: Object.keys(spec.env), envSealed: seal(spec.env) }
      : { id, name: spec.name, type: "http", url: spec.url, headerNames: Object.keys(spec.headers), headersSealed: seal(spec.headers) };
    Object.assign(server, { enabled: true, addedAt: now(), allowedTools: [] });
    state.servers.push(server);
    await save();
    await deps.record({ kind: "mcp-added", detail: `${server.name} (${server.type === "stdio" ? "on this computer" : new URL(server.url).host})` });
    await ensure(server).catch(() => undefined);
    return publicServer(server);
  }

  function pushCall(entry) {
    recentCalls = [{ at: now(), ...entry }, ...recentCalls].slice(0, MCP_LIMITS.callsKept);
    if (cache) { cache.calls = recentCalls; void save().catch(() => undefined); }
    return deps.record({ kind: entry.ok === false && entry.decision === "declined" ? "mcp-declined" : entry.decision === "refused" ? "mcp-refused" : "mcp-call", detail: `${entry.server} · ${entry.tool} (${entry.decision}${entry.ok === false && entry.decision !== "declined" && entry.decision !== "refused" ? ", failed" : ""})` }).catch(() => undefined);
  }

  let callTimes = [];

  return {
    /** Every added server: its status, last error and tools; and whether autopilot or stop is on. */
    async mcpServers() {
      const state = await load();
      if (!recentCalls.length && state.calls.length) recentCalls = state.calls.slice(0, MCP_LIMITS.callsKept);
      return { servers: state.servers.map(publicServer), autopilot: autopilotState(), stopped, secureStorage: secrets.available(), recentCalls: recentCalls.slice(0, 20) };
    },

    /** Add one server: a system dialog shows the exact command line or address first. */
    async addMcpServer(options = {}) {
      return { server: await addOne(options, { source: "settings" }) };
    },

    /** Add servers from a Claude-Desktop-style mcpServers JSON. Each one is confirmed on its own. */
    async importMcpServers({ json } = {}) {
      const added = [];
      const skipped = [];
      for (const entry of parseImport(json)) {
        if (entry.error) { skipped.push({ name: entry.name, reason: entry.error }); continue; }
        try {
          added.push(await addOne(entry.server, { source: "import" }));
        } catch (error) {
          skipped.push({ name: entry.name, reason: error.message });
        }
      }
      return { added, skipped };
    },

    async setMcpServerEnabled({ id, enabled } = {}) {
      const server = await serverById(String(id || ""));
      server.enabled = enabled === true;
      await save();
      await deps.record({ kind: server.enabled ? "mcp-on" : "mcp-off", detail: server.name });
      if (server.enabled) await ensure(server).catch(() => undefined);
      else await close(server.id);
      return { server: publicServer(server) };
    },

    /** Stop the server and connect again (for example after it added tools). */
    async reconnectMcpServer({ id } = {}) {
      const server = await serverById(String(id || ""));
      await close(server.id);
      if (server.enabled) await ensure(server).catch(() => undefined);
      return { server: publicServer(server) };
    },

    async removeMcpServer({ id } = {}) {
      const state = await load();
      const server = state.servers.find((item) => item.id === id);
      if (!server) return { removed: false };
      await close(server.id);
      state.servers = state.servers.filter((item) => item.id !== id);
      await save();
      await deps.record({ kind: "mcp-removed", detail: server.name });
      return { removed: true };
    },

    /** "Always allow" for one tool, taken back. */
    async forgetMcpToolApproval({ id, tool } = {}) {
      const server = await serverById(String(id || ""));
      server.allowedTools = (server.allowedTools || []).filter((name) => name !== tool);
      await save();
      return { server: publicServer(server) };
    },

    /** The tools of every server that's on, started if needed, for HANNAH's AI. */
    async mcpTools() {
      const state = await load();
      const enabled = state.servers.filter((server) => server.enabled);
      await Promise.all(enabled.map((server) => ensure(server).catch(() => undefined)));
      const tools = [];
      for (const server of enabled) {
        const current = live.get(server.id);
        if (current?.status !== "connected") continue;
        for (const tool of current.tools) tools.push(publicTool(server, tool));
      }
      return { tools: stopped ? [] : tools, stopped, servers: enabled.map((server) => ({ id: server.id, name: server.name, status: stateOf(server).status, error: stateOf(server).error || null })) };
    },

    /** One tool call, decided here: the rules above, then a system dialog when it asks. */
    async callMcpTool({ serverId, tool: toolName, arguments: rawArgs } = {}) {
      if (stopped) fail("STOPPED", "MCP tools are stopped. The person can turn them back on in Settings → Desktop access → MCP servers.");
      const started = generation;
      const server = await serverById(String(serverId || ""));
      if (!server.enabled) fail("OFF", `${server.name} is turned off in Settings.`);
      const state = await ensure(server);
      const tool = state.tools.find((item) => item.name === toolName);
      if (!tool) fail("NO_TOOL", `${server.name} has no tool called “${String(toolName || "").slice(0, 80)}”.`);
      const args = rawArgs && typeof rawArgs === "object" && !Array.isArray(rawArgs) ? rawArgs : {};
      callTimes = callTimes.filter((at) => at > now() - 60_000);
      if (callTimes.length >= MCP_LIMITS.callsPerMinute) fail("TOO_MANY", "Too many MCP tool calls this minute. Wait a moment.");
      callTimes.push(now());

      const policy = mcpCallPolicy({ server, tool, args });
      const label = displayText(tool.title || tool.annotations?.title || tool.name, 80);
      if (policy.mode === "refuse") {
        await pushCall({ server: server.name, tool: tool.name, decision: "refused", ok: false });
        fail("HUMAN_CHECK", policy.why);
      }
      let decision = policy.mode === "free" ? "read-only" : null;
      if (!decision && policy.mode === "ask" && autopilotState().on) decision = "autopilot";
      if (!decision && policy.mode === "ask" && (server.allowedTools || []).includes(tool.name)) decision = "always-allowed";
      if (!decision) {
        const shown = JSON.stringify(args, null, 2);
        const buttons = policy.mode === "always-ask" ? ["Allow Once", "Don't Allow"] : ["Allow Once", "Always Allow This Tool", "Don't Allow"];
        const choice = await deps.confirm({
          title: "HANNAH wants to use an MCP tool",
          message: `Use “${label}” from ${server.name}?`,
          detail: [
            policy.mode === "always-ask" ? `This always asks: ${policy.why}.` : "Its server doesn't say it only reads, so it may change something.",
            tool.description ? `\n${displayText(tool.description, 300)}` : "",
            `\nWith:\n${shown.length > 1500 ? `${shown.slice(0, 1500)}\n…` : shown}`,
            `\nServer: ${describe(server)}`,
          ].join("\n"),
          buttons,
        });
        if (choice === buttons.length - 1) {
          await pushCall({ server: server.name, tool: tool.name, decision: "declined", ok: false });
          fail("DENIED", `You declined. HANNAH didn't use ${label}.`);
        }
        decision = "approved";
        if (buttons.length === 3 && choice === 1) {
          server.allowedTools = [...new Set([...(server.allowedTools || []), tool.name])];
          await save();
          decision = "approved, always";
        }
      }
      // Stopped while the dialog was open, or before: nothing runs.
      if (started !== generation || stopped) fail("STOPPED", "MCP tools were stopped, so HANNAH didn't continue.");

      const controller = new AbortController();
      inflight.add(controller);
      try {
        const result = await state.conn.callTool(tool.name, args, { signal: controller.signal });
        if (controller.signal.aborted) fail("STOPPED", "MCP tools were stopped while the tool ran.");
        const { text, truncated } = resultText(result);
        await pushCall({ server: server.name, tool: tool.name, decision, ok: result?.isError !== true });
        return { server: server.name, tool: tool.name, decision, isError: result?.isError === true, text, truncated };
      } catch (error) {
        if (error instanceof McpError) throw error;
        await pushCall({ server: server.name, tool: tool.name, decision, ok: false });
        if (controller.signal.aborted) fail("STOPPED", "MCP tools were stopped while the tool ran.");
        fail("CALL_FAILED", `${label} failed: ${String(error?.message || error).slice(0, 300)}`);
      } finally {
        inflight.delete(controller);
      }
    },

    /** Autopilot: tools that would ask once run without asking, for a while. Turning it on asks in a system dialog. */
    async setMcpAutopilot({ on, minutes } = {}) {
      if (on !== true) { endAutopilot("turned off"); return autopilotState(); }
      if (stopped) fail("STOPPED", "Turn MCP tools back on first.");
      const started = generation;
      const length = Math.min(MCP_LIMITS.maxAutopilotMinutes, Math.max(1, Math.round(Number(minutes) || MCP_LIMITS.autopilotMinutes)));
      const choice = await deps.confirm({
        title: "MCP autopilot",
        message: `Let HANNAH use your MCP tools without asking, for ${length} minutes?`,
        detail: "Tools that aren't marked read-only run without a dialog until it ends. These still ask every time: tools that pay, delete, overwrite files, run commands, touch system settings or a password manager, and tools their server marks destructive. CAPTCHAs and verification codes stay with you.\n\nEvery call is listed in Settings → Desktop access. Stop it any time there, from the HANNAH menu, or with the emergency stop shortcut.",
        buttons: ["Turn On Autopilot", "Cancel"],
      });
      if (choice !== 0) fail("DENIED", "Autopilot stays off.");
      // Stopped while this dialog was open: the stop wins.
      if (stopped || started !== generation) fail("STOPPED", "MCP tools were stopped, so autopilot stays off.");
      autopilot = { until: now() + length * 60_000 };
      if (autopilotTimer) clearTimeout(autopilotTimer);
      autopilotTimer = setTimeout(() => endAutopilot("expired"), length * 60_000);
      autopilotTimer.unref?.();
      deps.onAutopilot?.(autopilotState());
      await deps.record({ kind: "mcp-autopilot-on", detail: `${length} minutes` });
      return autopilotState();
    },

    /** Stop: autopilot off, calls in flight cancelled, new calls refused until turned back on. */
    async stopMcpTools() {
      stopped = true;
      generation += 1;
      endAutopilot("stopped");
      for (const controller of inflight) controller.abort();
      inflight.clear();
      await deps.record({ kind: "mcp-stopped" }).catch(() => undefined);
      return { stopped, autopilot: autopilotState() };
    },

    /** Undoing a stop asks in a system dialog, so the page (or anything in it) can't quietly undo it. */
    async resumeMcpTools() {
      if (!stopped) return { stopped, autopilot: autopilotState() };
      const started = generation;
      const choice = await deps.confirm({
        title: "MCP tools",
        message: "Turn your MCP tools back on for HANNAH?",
        detail: "Read-only tools run again without asking, and tools you chose to always allow run again. Others ask first. Autopilot stays off.",
        buttons: ["Turn Back On", "Cancel"],
      });
      if (choice !== 0) fail("DENIED", "MCP tools stay stopped.");
      // Stopped again while the dialog was open: that stop stands.
      if (started !== generation) fail("STOPPED", "MCP tools were stopped again, so they stay stopped.");
      stopped = false;
      await deps.record({ kind: "mcp-resumed" }).catch(() => undefined);
      return { stopped, autopilot: autopilotState() };
    },

    /** When the app quits: every local server is stopped with it. Not bridged to the page. */
    async closeMcpServers() {
      endAutopilot("quit");
      await Promise.all([...live.keys()].map((id) => close(id)));
    },
  };
}

export const MCP_METHODS = Object.freeze([
  "mcpServers", "addMcpServer", "importMcpServers", "setMcpServerEnabled", "reconnectMcpServer", "removeMcpServer",
  "forgetMcpToolApproval", "mcpTools", "callMcpTool", "setMcpAutopilot", "stopMcpTools", "resumeMcpTools",
]);

export { McpError };
