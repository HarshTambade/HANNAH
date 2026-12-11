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
//             "grant"      changes what HANNAH may do (sharing a folder, turning
//                          a channel on, a startup routine): always "ask"
//   risk    "low" | "normal" (default) | "high" | "never". "high" asks in every
//           mode, autopilot included; "never" is refused. decide raises the risk
//           itself for what it recognises (destructive commands, commands that
//           reach outside the granted folder), so a caller can't lower it.
//   scope   Where: { folderId, app, bundleId, browser: true, host, server, remote: true }.
//           remote: the request came from outside the person's own chat (a
//           server workflow, a teammate's task): always "ask". server: an MCP
//           server's name; autopilot covers it only if the person granted it.
//   detail  What, for the dialog and the log: { summary, command, path, why }.
//           why: the reason a "high" action is high, shown if autopilot is on.
//           It's redacted before it's logged, but don't put secrets in it.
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
export const POLICY_LIMITS = Object.freeze({ autopilotMinutes: 30, maxAutopilotMinutes: 120, rules: 100, logEntries: 200, scopeItems: 10 });

const KINDS = new Set(["read", "observe", "navigate", "write", "command", "control", "send", "open-app", "grant"]);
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
    autopilotCovers: () => false,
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

  async function settings() {
    const state = await deps.load();
    const stored = state.permissions && typeof state.permissions === "object" ? state.permissions : {};
    state.permissions = {
      mode: PERMISSION_MODES[stored.mode] ? stored.mode : "ask",
      rules: Array.isArray(stored.rules) ? stored.rules.filter((rule) => rule && typeof rule.id === "string" && (rule.kind === "command" || rule.kind === "write") && typeof rule.folderId === "string") : [],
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

  async function decide(request = {}) {
    const kind = KINDS.has(request.kind) ? request.kind : "grant";
    const scope = request.scope ?? {};
    const { risk } = assess({ ...request, kind });
    if (risk === "never") return "deny";
    if (risk === "high" || kind === "grant" || scope.remote) return "ask";
    if (autopilotState() && covers({ kind, scope })) return "allow";
    const state = await settings();
    if (LOOKING.has(kind) && state.permissions.mode === "risky-only" && !scope.server) return "allow";
    if (kind === "command" && scope.folderId) {
      const command = request.detail?.command;
      if (state.allowedCommands?.some((item) => item.folderId === scope.folderId && item.command === String(command ?? "").trim())) return "allow";
      if (state.permissions.rules.some((rule) => rule.kind === "command" && rule.folderId === scope.folderId && ruleMatches(rule, command))) return "allow";
    }
    if (kind === "write" && scope.folderId && state.permissions.rules.some((rule) => rule.kind === "write" && rule.folderId === scope.folderId)) return "allow";
    return "ask";
  }

  /** Why the decision went the way it did, for the log. */
  async function reasonFor(request, decision) {
    if (decision !== "allow") return decision;
    if (autopilot && covers({ kind: request.kind, scope: request.scope ?? {} })) return "autopilot";
    const state = await settings();
    return LOOKING.has(request.kind) && state.permissions.mode === "risky-only" ? "mode" : "rule";
  }

  async function confirm(request = {}, dialog) {
    let decision = await decide(request);
    // Autopilot's yes holds only while the same autopilot runs: Stop pressed
    // while this was being logged means the action asks instead.
    const session = decision === "allow" && autopilot && covers({ kind: request.kind, scope: request.scope ?? {} }) ? autopilot.id : null;
    const stillOn = () => session !== null && autopilotState()?.id === session;
    const summary = request.detail?.summary || dialog?.message || request.kind;
    if (decision === "deny") {
      logLine({ decision: "refused", detail: summary });
      await deps.record({ kind: "policy-refused", detail: redact(summary, 160) }).catch(() => undefined);
      return -1;
    }
    if (decision === "allow") {
      const by = session ? "autopilot" : await reasonFor(request, decision);
      if (autopilot && by === "autopilot") autopilot.actions += 1;
      logLine({ decision: "allowed", by, detail: summary });
      await deps.record({ kind: "allowed-without-asking", detail: `${redact(summary, 160)} (${by === "autopilot" ? "autopilot" : by === "mode" ? "Ask for risky only" : "your rule"})` }).catch(() => undefined);
      // Checked last, after the awaits above: a Stop in between wins, and this asks.
      if (!session || stillOn()) return 0;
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
    return choice;
  }

  const api = {
    decide,
    confirm,
    /** The risk decide will use, and why it's high: callers use it to word a dialog. */
    assess,
    autopilotCovers: (request) => Boolean(autopilotState()) && covers(request),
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
      if (rule) await deps.record({ kind: "permission-rule-removed", folder: rule.folder, detail: rule.command || "write files" });
      return api.permissionStatus();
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
      if (!granted.length && !appNames.length && !browser && !serverNames.length) fail("INVALID", "Give autopilot something to work in: a shared folder, an app or HANNAH's browser.");
      const length = Math.max(1, Math.min(POLICY_LIMITS.maxAutopilotMinutes, Math.round(Number(minutes) || POLICY_LIMITS.autopilotMinutes)));
      const lines = [
        granted.length ? `Folders: ${granted.map((folder) => `${folder.name} (${folder.access === "read-write" ? "read and write" : "read only"})`).join(", ")}` : "Folders: none",
        `Apps: ${appNames.length ? appNames.join(", ") : "none"}`,
        `HANNAH's browser: ${browser ? "yes" : "no"}`,
        ...(serverNames.length ? [`Connected tools: ${serverNames.join(", ")}`] : []),
      ];
      const choice = await deps.confirm({
        title: "Put HANNAH on autopilot for this task?",
        message: `HANNAH wants to work on this without asking at each step: “${what}”`,
        detail: `For up to ${length} minutes, until the task is done or you press Stop:\n\n${lines.join("\n")}\n\nInside these she reads and writes files, runs commands${appNames.length || browser ? ", looks at the screen" : ""}, and uses these apps without asking. Tasks a workflow or teammate sends still ask. She still asks before paying or buying, deleting or overwriting anything outside these folders, destructive commands (rm -rf, sudo, git push --force, curl | sh, disk tools), and anything in System Settings, a terminal or a security panel. 2FA codes, CAPTCHAs and passkeys are handed back to you, and password managers are never touched.\n\nEvery action is listed in HANNAH's window. Stop at once from the menu bar, the banner in HANNAH, or ${stopShortcut}. Autopilot also ends when the screen locks, the computer sleeps or HANNAH quits.`,
        buttons: [`Allow for ${length} minutes`, "Don't allow"],
      });
      if (choice !== 0) {
        await deps.record({ kind: "autopilot-declined", detail: redact(what, 120) });
        fail("DENIED", "You declined. HANNAH will keep asking at each step.");
      }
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
      const ended = end(known.includes(reason) ? reason : "stopped");
      return { stopped: Boolean(ended), autopilot: null };
    },

    autopilot: autopilotState,
  };
  return api;
}

/** Methods the web page may call (core.mjs bridges them). Each one that loosens anything asks in a native dialog. */
export const POLICY_METHODS = Object.freeze(["permissionStatus", "setPermissionMode", "addPermissionRule", "removePermissionRule", "startAutopilot", "stopAutopilot"]);
