// HANNAH's permission policy: the one place that decides whether an action
// the desktop tools take runs, asks the person in a native dialog, or is
// refused. core.mjs, control.mjs and messages.mjs call it at every place they
// used to open a dialog themselves, so the person's chosen mode, their
// always-allow rules and a running autopilot apply the same way everywhere.
//
// ----- Contract -----------------------------------------------------------
//
//   await policy.decide({ kind, risk, scope, detail }) → "allow" | "ask" | "deny"
//
//   kind    What the action does.
//             "read" | "observe" | "navigate"   looks, changes nothing
//             "write"      creates or changes a file (scope.folderId)
//             "command"    runs a program (scope.folderId, detail.command)
//             "control"    acts in an app or HANNAH's browser (scope.app or scope.browser)
//             "send"       sends, posts or submits something to someone else
//             "open-app"   opens an app (scope.app)
//             "mcp"        calls a tool on an MCP server the person added (mcp.mjs;
//                          scope.server, scope.serverId, scope.tool)
//             "grant"      changes what HANNAH may do (sharing a folder, turning
//                          a channel on, a startup routine): always "ask"
//   risk    "low" | "normal" (default) | "high" | "never". "high" asks in every
//           mode, autopilot included; "never" is refused. decide raises the risk
//           itself for what it recognises (destructive commands, commands that
//           reach outside the granted folder), so a caller can't lower it.
//   scope   Where: { folderId, app, bundleId, browser: true, host, server, serverId, tool, remote: true }.
//           remote: the request came from outside the person's own chat (a
//           server workflow, a teammate's task): always "ask". server: an MCP
//           server's name; autopilot covers it only if the person granted it
//           ("MCP tools" in the autopilot dialog). A "read" with scope.server
//           is a tool its server marks read-only (readOnlyHint): it runs
//           without asking in every mode, like reading a shared folder.
//   detail  What, for the dialog and the log: { summary, command, path, why }.
//           why: the reason a "high" action is high, shown if autopilot is on.
//           It's redacted before it's logged, but don't put secrets in it.
//
//   MCP tools (mcp.mjs) map onto this like everything else:
//     readOnlyHint                      kind "read", scope.server: "allow"
//     an ordinary tool                  kind "mcp": "ask" in both modes, unless the
//                                       person's "always allow this tool" rule
//                                       (kind "mcp-tool") or an autopilot whose
//                                       scope names the server covers it
//     destructiveHint, paying, deleting,
//     overwriting, commands, System
//     Settings, password managers       risk "high": "ask", autopilot included
//     CAPTCHAs, passkeys, codes         risk "never": refused, never called
//
//   A request from another of the person's devices (Continuity.ts: "do this on
//   my laptop") is remote too. While the chat turn that runs it is open
//   (beginRemoteRequest … endRemoteRequest), every decision is made as if
//   scope.remote were set: it asks on this device, rules and autopilot don't
//   cover it, and the person here answers each dialog.
//
//   decide shows nothing and changes nothing, so it can be called to preview.
//   "allow" means run without a dialog, "ask" means show the person a native
//   dialog first, "deny" means don't do it.
//
//   await policy.confirm(request, dialog) → number
//   decide, then the dialog when it says "ask": returns the index of the
//   button the person pressed, 0 (the first button, which is always "do it")
//   when the policy allowed it without asking, and -1 when it's denied. Every
//   decision is written to the activity log, and to autopilot's live log while
//   it runs.
//
//   await policy.confirmDetailed(request, dialog) → { choice, by }
//   confirm, and why: by is "autopilot", "rule", "mode", "read-only", "asked"
//   (the dialog was shown) or "refused".
//
// ----- Modes --------------------------------------------------------------
//
//   "ask"         Ask every time (the default, and how HANNAH always worked):
//                 every place that asks, asks. Rules the person saved apply.
//   "risky-only"  Ask for risky only: reading, looking and navigating don't
//                 ask; writes, commands, app actions and sends ask unless one of
//                 the person's rules allows them.
//   Autopilot     A session for one task, never saved: the person approves the
//                 task, the folders, the apps and a time limit in one native
//                 dialog, then actions inside that scope run without asking
//                 until the task finishes, the time is up, the person presses
//                 Stop, the screen locks, the computer sleeps or HANNAH quits.
//
//   In every mode: payments, deleting or overwriting outside a granted folder,
//   2FA codes, CAPTCHAs and passkeys, password managers, System Settings and
//   security panels, and destructive commands (rm -rf, sudo, git push --force,
//   curl | sh, disk tools) are "high" and ask, or are refused by the callers'
//   own lists (NEVER_PRESS, NEVER_CONTROL, HUMAN_CHECK).
//
// No Electron imports here, so the rules can be tested with plain Node.
import { randomUUID } from "node:crypto";
import path from "node:path";

export const PERMISSION_MODES = Object.freeze({ ask: "Ask every time", "risky-only": "Ask for risky only" });
export const POLICY_LIMITS = Object.freeze({ autopilotMinutes: 30, maxAutopilotMinutes: 120, rules: 100, logEntries: 200, scopeItems: 10, remoteRequestMinutes: 30, remoteRequests: 10 });

const KINDS = new Set(["read", "observe", "navigate", "write", "command", "control", "send", "open-app", "mcp", "grant"]);
const LOOKING = new Set(["read", "observe", "navigate"]);
const RISKS = ["low", "normal", "high", "never"];

class PolicyError extends Error {
  constructor(code, message) {
    super(message);
    this.code = code;
  }
}
const fail = (code, message) => { throw new PolicyError(code, message); };

// ----- commands -----

/** Split a command line into words, honouring simple quotes. Only for judging risk: core.mjs parses for running. */
function words(text) {
  const out = [];
  let current = "";
  let quote = null;
  let has = false;
  for (const char of String(text ?? "")) {
    if (quote) { if (char === quote) quote = null; else current += char; continue; }
    if (char === '"' || char === "'") { quote = char; has = true; continue; }
    if (/\s/.test(char)) { if (has) { out.push(current); current = ""; has = false; } continue; }
    current += char;
    has = true;
  }
  if (has) out.push(current);
  return out;
}

const programName = (word) => path.basename(String(word || "")).toLowerCase().replace(/\.(exe|com|cmd|bat)$/, "");
const LAUNCHERS = new Set(["env", "nohup", "nice", "ionice", "timeout", "gtimeout", "xargs", "time", "stdbuf", "command", "exec", "busybox", "watch", "caffeinate", "arch", "chroot", "setsid", "unbuffer", "start", "npx", "bunx"]);
const ADMIN = new Set(["sudo", "su", "doas", "pkexec", "runas", "gsudo"]);
const DISK = new Set(["dd", "fdisk", "gdisk", "sfdisk", "diskutil", "diskpart", "format", "parted", "wipefs", "shred", "srm", "newfs", "hdiutil"]);
/** Programs that create, change or delete files named in their arguments. */
/** Programs that reach other apps or system settings, where the folder's scope means nothing. */
const SYSTEM_REACH = new Set(["osascript", "open", "xdg-open", "gio", "shortcuts", "automator", "defaults", "security", "tccutil", "killall", "pkill", "kill", "taskkill", "networksetup", "systemsetup", "pmset", "scutil", "csrutil", "spctl", "profiles", "dscl", "nvram", "kmutil", "kextload", "gsettings", "dconf", "nmcli"]);
/** git's own options before the subcommand: these take the next word as their value. */
const GIT_VALUE_OPTIONS = new Set(["-c", "-C", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"]);
const FILE_CHANGERS = new Set(["rm", "rmdir", "del", "erase", "rd", "mv", "move", "cp", "copy", "rsync", "ln", "touch", "mkdir", "chmod", "chown", "chgrp", "tee", "truncate", "install", "tar", "unzip", "zip", "sed", "perl", "dd", "ditto", "xcopy", "robocopy", "trash"]);

/** An argument that names something outside the folder the command runs in. */
const reachesOutside = (arg) => {
  const value = String(arg).replace(/^-{1,2}[\w-]+=/, "");
  return /^(\/|~|[a-zA-Z]:[\\/]|\\\\)/.test(value) || value.split(/[\\/]/).includes("..");
};

/**
 * Why a command needs the person's yes in every mode, or null. Destructive
 * commands (rm -rf, sudo, git push --force, curl | sh, disk tools) and
 * commands that change files outside the folder they run in. Exported for tests.
 */
export function destructiveCommand(text) {
  const raw = String(text ?? "");
  if (/(curl|wget|iwr|invoke-webrequest)\b[^|]*\|\s*(sudo\s+)?(sh|bash|zsh|fish|dash|ksh|python\d?|node|perl|ruby|iex|powershell|pwsh)\b/i.test(raw)) return "it pipes a download into a shell";
  const all = words(raw);
  let index = 0;
  while (index < all.length && LAUNCHERS.has(programName(all[index]))) {
    index += 1;
    while (index < all.length && /^(-|\w+=|\d+(\.\d+)?[smhd]?$)/.test(all[index])) index += 1;
  }
  const program = programName(all[index]);
  const args = all.slice(index + 1);
  const lower = args.map((arg) => arg.toLowerCase());
  const flag = (re) => lower.some((arg) => re.test(arg));
  if (!program) return null;
  if (ADMIN.has(program)) return "it runs as an administrator";
  if (DISK.has(program) || program.startsWith("mkfs")) return "it erases or reformats disks or files";
  if (["sh", "bash", "zsh", "fish", "dash", "ksh", "cmd", "powershell", "pwsh"].includes(program)) return "it starts a shell";
  if (SYSTEM_REACH.has(program)) return "it reaches other apps or system settings, outside the granted folder";
  if (program === "rimraf" || program === "del-cli") return "it deletes files recursively or by force";
  if (["rm", "del", "erase", "rd", "rmdir", "remove-item"].includes(program)) {
    if (flag(/^-[a-z]*[rf][a-z]*$/i) || flag(/^--(recursive|force)$/) || flag(/^\/[sq]$/) || flag(/^-(recurse|force)$/) || lower.some((arg) => arg.includes("*"))) return "it deletes files recursively or by force";
  }
  if (program === "find" && flag(/^-(delete|exec|execdir|ok)$/)) return "it can delete or change every file it finds";
  if (program === "git") {
    // git -C <dir>, -c <key=value>, --git-dir=… come before the subcommand: skip them, and a
    // repository named outside the folder is outside the grant.
    let at = 0;
    while (at < args.length && args[at].startsWith("-")) {
      const [name, inline] = args[at].split(/=(.*)/s);
      const value = GIT_VALUE_OPTIONS.has(name) ? (inline ?? args[at + 1]) : null;
      if ((name === "-C" || name === "--git-dir" || name === "--work-tree") && value !== null && value !== undefined && reachesOutside(value)) return "it works on a repository outside the granted folder";
      // -c alias.x='!…' or core.sshCommand=… runs any program.
      if (name === "-c" || name === "--config-env" || name === "--exec-path") return "it changes git's settings for this command, which can run other programs";
      at += GIT_VALUE_OPTIONS.has(name) && inline === undefined ? 2 : 1;
    }
    args.splice(0, at);
    lower.splice(0, at);
    const sub = lower[0];
    if (sub === "push" && (flag(/^(-f|--force|--force-with-lease(=.*)?|--mirror|--delete|-d|--prune)$/) || args.slice(1).some((arg) => /^[+:]/.test(arg)))) return "it rewrites or deletes history on a remote";
    if (sub === "reset" && flag(/^--hard$/)) return "it throws away uncommitted work";
    if (sub === "clean" && flag(/^-[a-z]*f/)) return "it deletes untracked files";
    if ((sub === "checkout" || sub === "restore") && (lower.includes("--") || lower.includes(".")) && !flag(/^-b$/)) return "it throws away uncommitted changes";
    if (sub === "branch" && flag(/^(-d|-D|--delete)$/i)) return "it deletes a branch";
    if (sub === "stash" && ["drop", "clear"].includes(lower[1])) return "it deletes stashed work";
    if (["filter-branch", "filter-repo", "update-ref", "reflog", "gc"].includes(sub)) return "it rewrites or prunes history";
  }
  if (["npm", "pnpm", "yarn", "cargo", "twine", "gem"].includes(program) && ["publish", "unpublish", "yank", "upload", "push"].includes(lower[0])) return "it publishes a package for everyone";
  if (["chmod", "chown", "chgrp"].includes(program) && flag(/^-[a-z]*r/i)) return "it changes permissions on a whole tree";
  if (FILE_CHANGERS.has(program) && args.some(reachesOutside)) return "it may change files outside the granted folder";
  return null;
}

/**
 * A rule pattern as the person wrote it: an exact command ("git status"), or
 * a prefix ending in * ("npm test*"), which matches the command and anything
 * after it from the next word on ("npm test", "npm test -- --watch", not
 * "npm testify"). Exported for tests.
 */
export function parseRulePattern(input) {
  const text = String(input ?? "").replace(/\s+/g, " ").trim();
  if (!text) fail("INVALID", "Write the command, such as “git status” or “npm test*”.");
  if (text.length > 300) fail("INVALID", "That pattern is too long.");
  if (/[|&;<>`$(){}\r\n]/.test(text)) fail("INVALID", "Rules are for one program without a shell: no pipes, redirects or chaining.");
  const prefix = text.endsWith("*");
  const command = (prefix ? text.slice(0, -1) : text).trim();
  if (!command || command.includes("*")) fail("INVALID", "Only one * is allowed, at the end, such as “npm test*”.");
  const program = programName(words(command)[0]);
  if (prefix && LAUNCHERS.has(program)) fail("INVALID", `“${program}” starts other programs, so a prefix rule for it would allow anything. Write the exact command instead.`);
  const why = destructiveCommand(command);
  if (why) fail("INVALID", `HANNAH always asks before that command because ${why}, so it can't be always allowed.`);
  return { match: prefix ? "prefix" : "exact", command };
}

/** Whether a saved command rule covers a command line. Exported for tests. */
export function ruleMatches(rule, command) {
  const text = String(command ?? "").replace(/\s+/g, " ").trim();
  const wanted = String(rule?.command ?? "").replace(/\s+/g, " ").trim();
  if (!text || !wanted) return false;
  if (rule.match === "prefix") return text === wanted || text.startsWith(`${wanted} `);
  return text === wanted;
}

// ----- logging -----

/** Hide what looks like a secret before anything is logged. Exported for tests. */
export function redact(input, limit = 300) {
  return String(input ?? "")
    .replace(/(https?:\/\/)[^\s/@:]+:[^\s/@]+@/gi, "$1[hidden]@")
    .replace(/\b(bearer|basic|token)(\s+)[A-Za-z0-9._~+/=-]{8,}/gi, "$1$2[hidden]")
    .replace(/(--?[\w-]*(?:pass(?:word)?|passwd|secret|token|api[_-]?key|apikey|auth|credential|private[_-]?key)[\w-]*)(=|\s+)("[^"]*"|'[^']*'|\S+)/gi, "$1$2[hidden]")
    .replace(/\b([\w-]*(?:pass(?:word)?|passwd|secret|token|api[_-]?key|apikey|credential)[\w-]*)(\s*[=:]\s*)("[^"]*"|'[^']*'|\S+)/gi, "$1$2[hidden]")
    .replace(/\b(sk-[A-Za-z0-9_-]{10,}|sk_(live|test)_[A-Za-z0-9]{10,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{30,}|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]+)\b/g, "[hidden]")
    .replace(/\s+/g, " ")
    .slice(0, limit);
}

// ----- the policy -----

/** A policy that asks every time: for code (and tests) that build a tool without one. */
export function alwaysAsk(confirm) {
  return {
    decide: async ({ risk } = {}) => (risk === "never" ? "deny" : "ask"),
    confirm: async (request, dialog) => (request?.risk === "never" ? -1 : confirm(dialog)),
    confirmDetailed: async (request, dialog) => (request?.risk === "never" ? { choice: -1, by: "refused" } : { choice: await confirm(dialog), by: "asked" }),
    autopilotCovers: () => false,
    remoteActive: () => false,
    note: () => undefined,
  };
}

/**
 * @param {{
 *   load: () => Promise<object>,        the plugin's settings store (desktop-access.json); permissions live in it
 *   save: () => Promise<void>,
 *   record: (entry: object) => Promise<void>,
 *   confirm: (dialog: { title: string, message: string, detail: string, buttons: string[] }) => Promise<number>,
 *   now?: () => number,
 *   onAutopilot?: (state: object) => void,   the menu bar indicator
 *   onAutopilotEnd?: (reason: string, ended: object) => Promise<void> | void,
 *   stopShortcut?: string,
 * }} deps
 */
export function createPolicy(deps) {
  const now = deps.now ?? Date.now;
  const stopShortcut = deps.stopShortcut || "Control+Option+Shift+Escape";
  let autopilot = null; // { id, task, folders: [{id,name}], apps: [names], browser, servers, startedAt, expiresAt, actions, asked, log }
  let timer = null;
  // Bumped by every Stop (and lock, sleep, quit), autopilot on or not: an autopilot dialog open at that moment doesn't start it.
  let stops = 0;
  // Requests from the person's other devices being run here now: id → { from, expiresAt }. Never saved.
  const remoteRequests = new Map();
  const remoteActive = () => {
    for (const [id, item] of remoteRequests) if (item.expiresAt <= now()) remoteRequests.delete(id);
    return remoteRequests.size > 0;
  };
  /** The request as decided: remote while another device's request runs here. */
  const effective = (request = {}) => (remoteActive() && !request.scope?.remote ? { ...request, scope: { ...(request.scope ?? {}), remote: true } } : request);

  async function settings() {
    const state = await deps.load();
    const stored = state.permissions && typeof state.permissions === "object" ? state.permissions : {};
    state.permissions = {
      mode: PERMISSION_MODES[stored.mode] ? stored.mode : "ask",
      rules: Array.isArray(stored.rules) ? stored.rules.filter((rule) => rule && typeof rule.id === "string" && (
        ((rule.kind === "command" || rule.kind === "write") && typeof rule.folderId === "string")
        || (rule.kind === "mcp-tool" && typeof rule.serverId === "string" && typeof rule.tool === "string"))) : [],
    };
    return state;
  }

  const autopilotState = () => {
    if (autopilot && autopilot.expiresAt <= now()) end("expired");
    if (!autopilot) return null;
    return {
      state: "active", id: autopilot.id, task: autopilot.task, folders: autopilot.folders.map((folder) => folder.name), apps: autopilot.apps, browser: autopilot.browser, servers: autopilot.servers,
      startedAt: autopilot.startedAt, expiresAt: autopilot.expiresAt, actions: autopilot.actions, asked: autopilot.asked, log: autopilot.log.slice(0, 50), stopShortcut,
    };
  };

  function logLine(entry) {
    if (!autopilot) return;
    autopilot.log = [{ at: now(), ...entry, detail: redact(entry.detail) }, ...autopilot.log].slice(0, POLICY_LIMITS.logEntries);
    deps.onAutopilot?.(autopilotState() ?? { state: "inactive" });
  }

  /**
   * End autopilot. The state goes first, synchronously, so an action that
   * checks the policy after Stop was pressed already asks.
   */
  function end(reason) {
    if (!autopilot) return null;
    const ended = autopilot;
    autopilot = null;
    if (timer) clearTimeout(timer);
    timer = null;
    deps.onAutopilot?.({ state: "inactive" });
    try {
      void Promise.resolve(deps.onAutopilotEnd?.(reason, ended)).catch(() => undefined);
    } catch {
      // Ending autopilot never fails because of what ends with it.
    }
    void deps.record({ kind: "autopilot-ended", detail: `${reason}: ${redact(ended.task, 120)} (${ended.actions} actions)` }).catch(() => undefined);
    return ended;
  }

  const sameApp = (a, b) => String(a || "").trim().toLowerCase() === String(b || "").trim().toLowerCase();
  /** Whether a running autopilot covers this scope (not the risk: decide checks that first). */
  function covers({ kind, scope = {} }) {
    if (!autopilot) return false;
    if (scope.remote) return false;
    if (scope.server) return autopilot.servers.some((name) => sameApp(name, scope.server));
    // Looking at the screen is part of a task that was given apps; a task given only folders doesn't need it.
    if (kind === "observe") return autopilot.apps.length > 0 || autopilot.browser;
    if (scope.browser) return autopilot.browser;
    if (kind === "control" && scope.session) return autopilot.apps.length > 0;
    if (scope.app || scope.bundleId) return autopilot.apps.some((name) => sameApp(name, scope.app) || sameApp(name, scope.bundleId));
    if (scope.folderId) return autopilot.folders.some((folder) => folder.id === scope.folderId);
    return false;
  }

  /** The risk after decide's own checks, and why it's high. */
  function assess({ kind, risk, detail = {} }) {
    let level = RISKS.includes(risk) ? risk : "normal";
    let why = detail.why || null;
    if (kind === "command" && level !== "never") {
      const destructive = destructiveCommand(detail.command);
      if (destructive) { level = "high"; why = destructive; }
    }
    return { risk: level, why };
  }

  /** The decision and why: "refused", "read-only", "autopilot", "mode", "rule", or null when it asks. */
  async function evaluate(input = {}) {
    const request = effective(input);
    const kind = KINDS.has(request.kind) ? request.kind : "grant";
    const scope = request.scope ?? {};
    const { risk } = assess({ ...request, kind });
    if (risk === "never") return { decision: "deny", by: "refused" };
    if (risk === "high" || kind === "grant" || scope.remote) return { decision: "ask", by: null };
    // A tool its MCP server marks read-only: free in every mode, like reading a shared folder.
    if (LOOKING.has(kind) && scope.server) return { decision: "allow", by: "read-only" };
    if (autopilotState() && covers({ kind, scope })) return { decision: "allow", by: "autopilot" };
    const state = await settings();
    if (LOOKING.has(kind) && state.permissions.mode === "risky-only") return { decision: "allow", by: "mode" };
    if (kind === "command" && scope.folderId) {
      const command = request.detail?.command;
      if (state.allowedCommands?.some((item) => item.folderId === scope.folderId && item.command === String(command ?? "").trim())) return { decision: "allow", by: "rule" };
      if (state.permissions.rules.some((rule) => rule.kind === "command" && rule.folderId === scope.folderId && ruleMatches(rule, command))) return { decision: "allow", by: "rule" };
    }
    if (kind === "write" && scope.folderId && state.permissions.rules.some((rule) => rule.kind === "write" && rule.folderId === scope.folderId)) return { decision: "allow", by: "rule" };
    // "Always allow this tool" from an MCP call dialog: that one tool of that one server.
    if (kind === "mcp" && scope.serverId && scope.tool && state.permissions.rules.some((rule) => rule.kind === "mcp-tool" && rule.serverId === scope.serverId && rule.tool === scope.tool)) return { decision: "allow", by: "rule" };
    return { decision: "ask", by: null };
  }

  const decide = async (request = {}) => (await evaluate(request)).decision;

  const ALLOWED_BY = { autopilot: "autopilot", mode: "Ask for risky only", rule: "your rule", "read-only": "its server says it only reads" };

  async function confirmDetailed(input = {}, dialog) {
    const request = effective(input);
    const evaluated = await evaluate(request);
    let decision = evaluated.decision;
    // Autopilot's yes holds only while the same autopilot runs: Stop pressed
    // while this was being logged means the action asks instead.
    const session = decision === "allow" && evaluated.by === "autopilot" && autopilot ? autopilot.id : null;
    const stillOn = () => session !== null && autopilotState()?.id === session;
    const summary = request.detail?.summary || dialog?.message || request.kind;
    if (decision === "deny") {
      logLine({ decision: "refused", detail: summary });
      await deps.record({ kind: "policy-refused", detail: redact(summary, 160) }).catch(() => undefined);
      return { choice: -1, by: "refused" };
    }
    if (decision === "allow") {
      const by = evaluated.by;
      if (autopilot && by === "autopilot") autopilot.actions += 1;
      logLine({ decision: "allowed", by, detail: summary });
      await deps.record({ kind: "allowed-without-asking", detail: `${redact(summary, 160)} (${ALLOWED_BY[by] ?? by})` }).catch(() => undefined);
      // Checked last, after the awaits above: a Stop in between wins, and this asks.
      if (!session || stillOn()) return { choice: 0, by };
      logLine({ decision: "stopped first", detail: summary });
      decision = "ask";
    }
    const { why } = assess(request);
    // While autopilot runs, say why this one still asks.
    const note = autopilot && !request.scope?.remote && request.kind !== "grant"
      ? `\n\nAutopilot is on for “${autopilot.task.slice(0, 120)}”, but this asks because ${why || (covers({ kind: request.kind, scope: request.scope ?? {} }) ? "it's always checked with you" : "it's outside what you gave the task")}.`
      : "";
    if (autopilot) autopilot.asked += 1;
    const choice = await deps.confirm(note ? { ...dialog, detail: `${dialog.detail || ""}${note}` } : dialog);
    logLine({ decision: choice === 0 ? "you allowed" : choice < 0 || choice === dialog.buttons.length - 1 ? "you declined" : "you chose", detail: summary });
    return { choice, by: "asked" };
  }

  const confirm = async (request, dialog) => (await confirmDetailed(request, dialog)).choice;

  const api = {
    decide,
    confirm,
    confirmDetailed,
    /** The risk decide will use, and why it's high: callers use it to word a dialog. */
    assess,
    autopilotCovers: (request) => Boolean(autopilotState()) && !remoteActive() && covers(request),
    /** Whether a request from another device is being run here: callers drop "always allow" buttons then. */
    remoteActive,

    /**
     * Another of the person's devices asked this one to do something, and the
     * chat turn that does it starts. Until endRemoteRequest (or 30 minutes),
     * every decision is remote: it asks here, whatever the mode, rules or
     * autopilot. Only tightens, so the page may call it; never saved.
     */
    async beginRemoteRequest({ id, from, minutes } = {}) {
      const key = String(id || "").slice(0, 100) || randomUUID();
      if (!remoteRequests.has(key) && remoteRequests.size >= POLICY_LIMITS.remoteRequests) remoteRequests.delete(remoteRequests.keys().next().value);
      const length = Math.max(1, Math.min(POLICY_LIMITS.remoteRequestMinutes, Math.round(Number(minutes) || POLICY_LIMITS.remoteRequestMinutes)));
      remoteRequests.set(key, { from: String(from || "another device").replace(/\s+/g, " ").slice(0, 80), expiresAt: now() + length * 60_000 });
      await deps.record({ kind: "remote-request-started", detail: `from ${remoteRequests.get(key).from}` }).catch(() => undefined);
      return { id: key, remote: true };
    },
    async endRemoteRequest({ id } = {}) {
      const ended = remoteRequests.delete(String(id || ""));
      return { ended, remote: remoteActive() };
    },
    /** Anything the tools record also goes to autopilot's live log while it runs. */
    note(entry) {
      if (autopilot && entry && !/^(autopilot-|allowed-without-asking$|policy-refused$)/.test(entry.kind || "")) logLine({ decision: "done", detail: `${entry.kind}${entry.folder ? ` · ${entry.folder}` : ""}${entry.detail ? ` · ${entry.detail}` : ""}` });
    },

    async permissionStatus() {
      const state = await settings();
      return {
        mode: state.permissions.mode,
        modes: PERMISSION_MODES,
        rules: [
          ...(state.allowedCommands || []).map((item) => ({ id: `exact:${item.folderId}:${item.command}`, kind: "command", match: "exact", command: item.command, folderId: item.folderId, folder: item.folder, addedAt: item.addedAt, legacy: true })),
          ...state.permissions.rules,
        ],
        autopilot: autopilotState(),
        stopShortcut,
      };
    },

    /** Loosening (to "Ask for risky only") asks in a native dialog; going back to asking every time doesn't. */
    async setPermissionMode({ mode } = {}) {
      if (!PERMISSION_MODES[mode]) fail("INVALID", "The mode is “ask” or “risky-only”.");
      const state = await settings();
      if (mode === state.permissions.mode) return api.permissionStatus();
      if (mode === "risky-only") {
        const choice = await deps.confirm({
          title: "Ask only for risky actions?",
          message: "HANNAH will read files in shared folders, look at your screen and browse in her own browser without asking first.",
          detail: "She still asks before writing files, running commands, acting in your apps and sending anything, unless you made a rule for it. Paying, deleting outside shared folders, destructive commands, 2FA codes, CAPTCHAs, passkeys, password managers and System Settings always ask.\n\nEverything she does stays in Recent activity.",
          buttons: ["Ask only for risky actions", "Keep asking every time"],
        });
        if (choice !== 0) return api.permissionStatus();
      }
      state.permissions.mode = mode;
      await deps.save();
      await deps.record({ kind: "permission-mode", detail: PERMISSION_MODES[mode] });
      return api.permissionStatus();
    },

    /** A rule the person adds: a command (exact or prefix) or writing in a folder. Shown in a native dialog first. */
    async addPermissionRule({ kind, folder, pattern } = {}) {
      if (kind !== "command" && kind !== "write") fail("INVALID", "A rule is for a command or for writing files.");
      if (!folder?.id) fail("NO_FOLDER", "Choose a shared folder for the rule.");
      const state = await settings();
      if (state.permissions.rules.length >= POLICY_LIMITS.rules) fail("LIMIT", `Up to ${POLICY_LIMITS.rules} rules.`);
      const parsed = kind === "command" ? parseRulePattern(pattern) : null;
      const exists = state.permissions.rules.find((rule) => rule.kind === kind && rule.folderId === folder.id && (!parsed || (rule.command === parsed.command && rule.match === parsed.match)));
      if (exists) return api.permissionStatus();
      const choice = await deps.confirm(kind === "command"
        ? {
          title: "Always allow a command?",
          message: parsed.match === "prefix" ? `HANNAH may run “${parsed.command}” followed by anything in ${folder.name} without asking.` : `HANNAH may run “${parsed.command}” in ${folder.name} without asking.`,
          detail: `${folder.path || folder.name}\n\nDestructive commands (deleting recursively, sudo, force-pushing, disk tools, anything reaching outside the folder) still ask. Remove the rule any time in Settings → Desktop access.`,
          buttons: ["Always allow", "Cancel"],
        }
        : {
          title: "Always allow writing files?",
          message: `HANNAH may create and change files in ${folder.name} without asking each time.`,
          detail: `${folder.path || folder.name}\n\nOnly inside this folder, and only while it's shared read-write. Remove the rule any time in Settings → Desktop access.`,
          buttons: ["Always allow", "Cancel"],
        });
      if (choice !== 0) return api.permissionStatus();
      state.permissions.rules = [{ id: randomUUID(), kind, ...(parsed ?? {}), folderId: folder.id, folder: folder.name, addedAt: now() }, ...state.permissions.rules];
      await deps.save();
      await deps.record({ kind: "permission-rule-added", folder: folder.name, detail: parsed ? `${parsed.command}${parsed.match === "prefix" ? " …" : ""}` : "write files" });
      return api.permissionStatus();
    },

    async removePermissionRule({ id } = {}) {
      const state = await settings();
      const rule = state.permissions.rules.find((item) => item.id === id);
      if (String(id || "").startsWith("exact:")) {
        // An "Always allow this exact command here" from a command dialog.
        const [, folderId, ...rest] = String(id).split(":");
        const command = rest.join(":");
        state.allowedCommands = (state.allowedCommands || []).filter((item) => !(item.folderId === folderId && item.command === command));
      } else {
        state.permissions.rules = state.permissions.rules.filter((item) => item.id !== id);
      }
      await deps.save();
      if (rule) await deps.record({ kind: "permission-rule-removed", folder: rule.folder, detail: rule.kind === "mcp-tool" ? `${rule.server} · ${rule.tool}` : rule.command || "write files" });
      return api.permissionStatus();
    },

    /**
     * "Always Allow This Tool", pressed in an MCP call's native dialog (mcp.mjs).
     * Not bridged to the page: only that dialog adds it. Tools that always ask
     * never get one, and autopilot or a remote request never adds one.
     */
    async allowMcpTool({ serverId, server, tool } = {}) {
      if (typeof serverId !== "string" || !serverId || typeof tool !== "string" || !tool) fail("INVALID", "Which MCP tool?");
      const state = await settings();
      if (state.permissions.rules.some((rule) => rule.kind === "mcp-tool" && rule.serverId === serverId && rule.tool === tool)) return;
      if (state.permissions.rules.length >= POLICY_LIMITS.rules) fail("LIMIT", `Up to ${POLICY_LIMITS.rules} rules.`);
      state.permissions.rules = [{ id: randomUUID(), kind: "mcp-tool", serverId, server: String(server || serverId).slice(0, 80), tool: tool.slice(0, 200), addedAt: now() }, ...state.permissions.rules];
      await deps.save();
      await deps.record({ kind: "permission-rule-added", detail: `${server || serverId} · ${tool}` });
    },

    /** The MCP tools the person always allows: [{ serverId, tool }]. */
    async mcpToolRules() {
      const state = await settings();
      return state.permissions.rules.filter((rule) => rule.kind === "mcp-tool").map((rule) => ({ serverId: rule.serverId, tool: rule.tool }));
    },

    /** "Ask again" for one MCP tool, or every tool of a server that was removed (tool omitted). */
    async forgetMcpTool({ serverId, tool } = {}) {
      const state = await settings();
      const before = state.permissions.rules.length;
      state.permissions.rules = state.permissions.rules.filter((rule) => !(rule.kind === "mcp-tool" && rule.serverId === serverId && (tool === undefined || rule.tool === tool)));
      if (state.permissions.rules.length !== before) await deps.save();
    },

    /** Rules for a folder that's no longer shared go with it. */
    async forgetFolder(folderId) {
      const state = await settings();
      state.permissions.rules = state.permissions.rules.filter((rule) => rule.folderId !== folderId);
    },

    /**
     * Start autopilot for one task, after one native dialog that states the
     * task, the folders, the apps and the time limit. Folders arrive resolved
     * by core.mjs ({ id, name, path, access }); apps are names.
     */
    async startAutopilot({ task, folders = [], apps = [], browser = false, servers = [], minutes } = {}) {
      if (autopilotState()) fail("AUTOPILOT_ACTIVE", `Autopilot is already on for “${autopilot.task}”. Finish or stop it first.`);
      const what = String(task || "").replace(/\s+/g, " ").trim().slice(0, 300);
      if (!what) fail("INVALID", "Say what the task is.");
      const appNames = [...new Set((Array.isArray(apps) ? apps : []).map((name) => String(name || "").replace(/\s+/g, " ").trim().slice(0, 80)).filter(Boolean))].slice(0, POLICY_LIMITS.scopeItems);
      const serverNames = [...new Set((Array.isArray(servers) ? servers : []).map((name) => String(name || "").trim().slice(0, 80)).filter(Boolean))].slice(0, POLICY_LIMITS.scopeItems);
      const granted = folders.slice(0, POLICY_LIMITS.scopeItems);
      if (!granted.length && !appNames.length && !browser && !serverNames.length) fail("INVALID", "Give autopilot something to work in: a shared folder, an app, HANNAH's browser or an MCP server.");
      const length = Math.max(1, Math.min(POLICY_LIMITS.maxAutopilotMinutes, Math.round(Number(minutes) || POLICY_LIMITS.autopilotMinutes)));
      const stopsBefore = stops;
      const lines = [
        granted.length ? `Folders: ${granted.map((folder) => `${folder.name} (${folder.access === "read-write" ? "read and write" : "read only"})`).join(", ")}` : "Folders: none",
        `Apps: ${appNames.length ? appNames.join(", ") : "none"}`,
        `HANNAH's browser: ${browser ? "yes" : "no"}`,
        `MCP tools: ${serverNames.length ? serverNames.join(", ") : "none"}`,
      ];
      const choice = await deps.confirm({
        title: "Put HANNAH on autopilot for this task?",
        message: `HANNAH wants to work on this without asking at each step: “${what}”`,
        detail: `For up to ${length} minutes, until the task is done or you press Stop:\n\n${lines.join("\n")}\n\nInside these she reads and writes files, runs commands${appNames.length || browser ? ", looks at the screen" : ""}, and uses these apps${serverNames.length ? " and these MCP servers' tools" : ""} without asking. Tasks a workflow or teammate sends still ask. She still asks before paying or buying, deleting or overwriting anything outside these folders, destructive commands (rm -rf, sudo, git push --force, curl | sh, disk tools), MCP tools their server marks destructive, and anything in System Settings, a terminal or a security panel. 2FA codes, CAPTCHAs and passkeys are handed back to you, and password managers are never touched.\n\nEvery action is listed in HANNAH's window. Stop at once from the menu bar, the banner in HANNAH, or ${stopShortcut}. Autopilot also ends when the screen locks, the computer sleeps or HANNAH quits.`,
        buttons: [`Allow for ${length} minutes`, "Don't allow"],
      });
      if (choice !== 0) {
        await deps.record({ kind: "autopilot-declined", detail: redact(what, 120) });
        fail("DENIED", "You declined. HANNAH will keep asking at each step.");
      }
      // Stop pressed while this dialog was open: the Stop wins.
      if (stops !== stopsBefore) fail("STOPPED", "You pressed Stop, so autopilot stays off.");
      if (autopilotState()) fail("AUTOPILOT_ACTIVE", `Autopilot is already on for “${autopilot.task}”. Finish or stop it first.`);
      const ms = length * 60_000;
      autopilot = { id: randomUUID(), task: what, folders: granted.map((folder) => ({ id: folder.id, name: folder.name })), apps: appNames, browser: browser === true, servers: serverNames, startedAt: now(), expiresAt: now() + ms, actions: 0, asked: 0, log: [] };
      timer = setTimeout(() => end("expired"), ms);
      timer.unref?.();
      deps.onAutopilot?.(autopilotState());
      await deps.record({ kind: "autopilot-started", detail: `${redact(what, 120)} (${length} min)` });
      return autopilotState();
    },

    /** The task is done (the model says so) or the person pressed Stop: autopilot ends at once. */
    async stopAutopilot({ reason } = {}) {
      const known = ["finished", "stopped", "emergency-stop", "quit", "lock-screen", "suspend", "expired"];
      const why = known.includes(reason) ? reason : "stopped";
      if (why !== "finished" && why !== "expired") stops += 1;
      const ended = end(why);
      return { stopped: Boolean(ended), autopilot: null };
    },

    autopilot: autopilotState,
  };
  return api;
}

/** Methods the web page may call (core.mjs bridges them). Each one that loosens anything asks in a native dialog. */
export const POLICY_METHODS = Object.freeze(["permissionStatus", "setPermissionMode", "addPermissionRule", "removePermissionRule", "startAutopilot", "stopAutopilot", "beginRemoteRequest", "endRemoteRequest"]);
