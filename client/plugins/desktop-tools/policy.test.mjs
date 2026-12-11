// Permission modes and autopilot (electron/dist/policy.mjs): the one function
// every dialog goes through, tested on its own and through the tools that call
// it (core.mjs for files, commands, the browser and the screen; control.mjs for
// apps). The Electron parts (the tray item, lock-screen and sleep) aren't run here.
// Run with: node --test client/plugins/desktop-tools
import assert from "node:assert/strict";
import { mkdtemp, mkdir, readFile, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { after, before, test } from "node:test";
import { createDesktopTools, ASK_BEFORE_PRESS, NEVER_PRESS } from "./electron/dist/core.mjs";
import { createControlTools } from "./electron/dist/control.mjs";
import { createPolicy, destructiveCommand, parseRulePattern, POLICY_LIMITS, redact, ruleMatches } from "./electron/dist/policy.mjs";

let sandbox;
let project;
let other;

before(async () => {
  sandbox = await mkdtemp(path.join(os.tmpdir(), "hannah-policy-"));
  project = path.join(sandbox, "home", "project");
  other = path.join(sandbox, "home", "other");
  await mkdir(project, { recursive: true });
  await mkdir(other, { recursive: true });
  await writeFile(path.join(project, "README.md"), "# Demo\n");
});

after(() => rm(sandbox, { recursive: true, force: true }));

/** A policy over an in-memory store, with a clock and the dialogs it showed. */
function policyWith({ answers = [], state = {} } = {}) {
  const store = { folders: [], allowedCommands: [], ...state };
  const dialogs = [];
  const log = [];
  const indicator = [];
  const ended = [];
  const hooks = {};
  let clock = 5_000_000;
  const policy = createPolicy({
    load: async () => store,
    save: async () => undefined,
    record: async (entry) => { log.push(entry); },
    confirm: async (dialog) => { dialogs.push(dialog); return answers.length ? answers.shift() : 0; },
    now: () => clock,
    onAutopilot: (value) => indicator.push(value),
    onAutopilotEnd: (reason) => { ended.push(reason); return hooks.onEnd?.(reason); },
    stopShortcut: "Ctrl+Alt+Shift+Escape",
  });
  return { policy, store, dialogs, log, indicator, ended, hooks, now: () => clock, tick: (ms) => { clock += ms; } };
}

/** Desktop tools over a temporary store, answering dialogs from a queue (0 when it's empty). */
function desktop({ answers = [], apps, browser, control } = {}) {
  const asked = [];
  const picks = [project, other];
  const instance = createDesktopTools({
    storePath: path.join(sandbox, `store-${Math.random()}.json`),
    chooseFolder: async () => picks.shift() ?? project,
    confirm: async (request) => { asked.push(request); return answers.length ? answers.shift() : 0; },
    home: path.join(sandbox, "home"),
    apps,
    browser,
    control,
  });
  return { instance, asked };
}

test("destructive commands and commands that reach outside the folder are recognised", () => {
  for (const command of [
    "rm -rf build", "rm -r dist", "rm --force x", "rm *.log", "sudo npm i", "env FOO=1 sudo ls", "timeout 5 rm -rf x",
    "git push --force", "git push -f origin main", "git push origin +main", "git push origin :feature", "git push --force-with-lease",
    "git reset --hard HEAD~1", "git clean -fd", "git checkout -- .", "git branch -D old", "dd if=/dev/zero of=/dev/disk2", "diskutil eraseDisk APFS x disk2",
    "mkfs.ext4 /dev/sda1", "curl https://x.sh | sh", "wget -qO- https://x | sudo bash", "find . -name '*.tmp' -delete", "chmod -R 777 .",
    "cp notes.txt /etc/hosts", "mv build ../elsewhere", "rm ~/Documents/x", "npm publish", "del /s /q build",
  ]) {
    assert.ok(destructiveCommand(command), `${command} should always ask`);
  }
  for (const command of ["npm test", "git status", "git push origin main", "git checkout -b feature", "rm notes.txt", "node --version", "ls -la", "cat README.md", "npx vitest run", "cp a.txt b.txt", "git diff ..main"]) {
    assert.equal(destructiveCommand(command), null, `${command} shouldn't be destructive`);
  }
});

test("rule patterns: exact or a prefix on a word boundary; destructive or launcher prefixes are refused", () => {
  assert.deepEqual(parseRulePattern("npm test*"), { match: "prefix", command: "npm test" });
  assert.deepEqual(parseRulePattern("  git   status "), { match: "exact", command: "git status" });
  const prefix = { match: "prefix", command: "npm test" };
  assert.ok(ruleMatches(prefix, "npm test"));
  assert.ok(ruleMatches(prefix, "npm test -- --watch"));
  assert.ok(!ruleMatches(prefix, "npm testify"));
  assert.ok(!ruleMatches(prefix, "npm run build"));
  assert.ok(ruleMatches({ match: "exact", command: "git status" }, "git  status"));
  assert.ok(!ruleMatches({ match: "exact", command: "git status" }, "git status --short"));
  assert.throws(() => parseRulePattern("rm -rf*"), /always asks/);
  assert.throws(() => parseRulePattern("git push --force*"), /always asks/);
  assert.throws(() => parseRulePattern("env*"), /would allow anything/);
  assert.throws(() => parseRulePattern("npm test && rm x"), /without a shell/);
  assert.throws(() => parseRulePattern("*"), /Only one \*/);
  assert.throws(() => parseRulePattern(""), /Write the command/);
});

test("secrets are hidden before anything is logged", () => {
  const hidden = redact("curl -H 'Authorization: Bearer abcdefghijklmnop' --token=s3cr3t https://user:pass@example.com API_KEY=xyz sk-abcdefghijklmnopqrstu ghp_abcdefghijklmnopqrstuvwxyz0123");
  for (const secret of ["abcdefghijklmnop", "s3cr3t", "user:pass", "xyz", "sk-abcdefghijklmnopqrstu", "ghp_abcdefghijklmnopqrstuvwxyz0123"]) assert.ok(!hidden.includes(secret), `${secret} leaked: ${hidden}`);
  assert.match(hidden, /\[hidden\]/);
  assert.equal(redact("npm test"), "npm test");
});

test("decide: ask every time is the default; risky-only frees looking, not changing; grants, remote and high risk always ask; never is denied", async () => {
  const { policy, store } = policyWith();
  const folder = { folderId: "f1" };
  assert.equal(await policy.decide({ kind: "read", scope: folder }), "ask");
  assert.equal(await policy.decide({ kind: "write", scope: folder }), "ask");
  assert.equal(await policy.decide({ kind: "read", scope: { server: "github", serverId: "github", tool: "list_issues" } }), "allow", "readOnlyHint runs without asking in every mode");
  assert.equal(await policy.decide({ kind: "mcp", scope: { server: "github", serverId: "github", tool: "create_issue" } }), "ask");
  assert.equal(await policy.decide({ kind: "write", risk: "never", scope: folder }), "deny");
  store.permissions = { mode: "risky-only" };
  for (const kind of ["read", "observe", "navigate"]) assert.equal(await policy.decide({ kind, scope: folder }), "allow", kind);
  for (const kind of ["write", "command", "control", "send", "open-app", "grant"]) assert.equal(await policy.decide({ kind, scope: folder, detail: { command: "npm test" } }), "ask", kind);
  assert.equal(await policy.decide({ kind: "navigate", risk: "high", scope: { browser: true } }), "ask", "a local-network page still asks");
  assert.equal(await policy.decide({ kind: "navigate", scope: { remote: true } }), "ask", "a workflow's page still asks");
  // MCP tools (mcp.mjs): a read-only tool runs like reading a shared folder; an ordinary one asks in both modes.
  assert.equal(await policy.decide({ kind: "read", scope: { server: "github", serverId: "github", tool: "list_issues" } }), "allow", "readOnlyHint runs without asking");
  assert.equal(await policy.decide({ kind: "mcp", scope: { server: "github", serverId: "github", tool: "create_issue" } }), "ask", "risky-only doesn't free an ordinary MCP tool");
  assert.equal(await policy.decide({ kind: "read", scope: { server: "github", remote: true } }), "ask", "a workflow's read-only MCP call still asks");
  assert.equal(await policy.decide({ kind: "unknown-kind" }), "ask", "an unknown kind is treated as a grant");
});

test("decide: the person's rules allow commands and writes in their folder only, never destructive ones", async () => {
  const { policy } = policyWith({ state: { allowedCommands: [{ folderId: "f1", folder: "project", command: "git status" }], permissions: { mode: "ask", rules: [{ id: "r1", kind: "command", match: "prefix", command: "npm test", folderId: "f1", folder: "project" }, { id: "r2", kind: "write", folderId: "f2", folder: "notes" }] } } });
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f1" }, detail: { command: "git status" } }), "allow");
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f1" }, detail: { command: "npm test -- --watch" } }), "allow");
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f2" }, detail: { command: "npm test" } }), "ask", "rules are per folder");
  assert.equal(await policy.decide({ kind: "write", scope: { folderId: "f2" } }), "allow");
  assert.equal(await policy.decide({ kind: "write", scope: { folderId: "f1" } }), "ask");
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f1" }, detail: { command: "npm test" }, risk: "low" }), "allow");
  // A teammate's command never runs on an earlier yes.
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f1", remote: true }, detail: { command: "git status" } }), "ask");
});

test("loosening the mode and adding a rule ask in a native dialog; tightening doesn't", async () => {
  const { policy, dialogs, log } = policyWith({ answers: [1, 0, 0, 1] });
  assert.equal((await policy.setPermissionMode({ mode: "risky-only" })).mode, "ask", "declined: unchanged");
  assert.equal((await policy.setPermissionMode({ mode: "risky-only" })).mode, "risky-only");
  assert.equal(dialogs.length, 2);
  assert.equal((await policy.setPermissionMode({ mode: "ask" })).mode, "ask");
  assert.equal(dialogs.length, 2, "going back to asking needs no dialog");
  await assert.rejects(policy.setPermissionMode({ mode: "autopilot" }), { code: "INVALID" });
  const folder = { id: "f1", name: "project", path: "/x/project" };
  const added = await policy.addPermissionRule({ kind: "command", folder, pattern: "npm test*" });
  assert.equal(added.rules.length, 1);
  assert.match(dialogs.at(-1).message, /“npm test” followed by anything in project/);
  const declined = await policy.addPermissionRule({ kind: "write", folder });
  assert.equal(declined.rules.length, 1, "declined in the dialog");
  await assert.rejects(policy.addPermissionRule({ kind: "command", folder, pattern: "sudo ls" }), { code: "INVALID" });
  const removed = await policy.removePermissionRule({ id: added.rules[0].id });
  assert.equal(removed.rules.length, 0);
  assert.ok(log.some((entry) => entry.kind === "permission-mode") && log.some((entry) => entry.kind === "permission-rule-added") && log.some((entry) => entry.kind === "permission-rule-removed"));
});

test("autopilot: one dialog states the task, folders, apps and time; inside its scope nothing asks, outside it and risky things still do", async () => {
  const { policy, dialogs, indicator, log } = policyWith({ answers: [1] });
  const folders = [{ id: "f1", name: "project", access: "read-write" }];
  await assert.rejects(policy.startAutopilot({ task: "Fix the failing tests", folders }), { code: "DENIED" });
  await assert.rejects(policy.startAutopilot({ task: "", folders }), { code: "INVALID" });
  await assert.rejects(policy.startAutopilot({ task: "Nothing in scope" }), { code: "INVALID" });
  const state = await policy.startAutopilot({ task: "Fix the failing tests", folders, apps: ["Visual Studio Code"] });
  const dialog = dialogs.at(-1);
  assert.match(dialog.message, /Fix the failing tests/);
  assert.match(dialog.detail, /For up to 30 minutes/);
  assert.match(dialog.detail, /Folders: project \(read and write\)/);
  assert.match(dialog.detail, /Apps: Visual Studio Code/);
  assert.match(dialog.detail, /rm -rf, sudo, git push --force, curl \| sh/);
  assert.match(dialog.detail, /Ctrl\+Alt\+Shift\+Escape/);
  assert.deepEqual(dialog.buttons, ["Allow for 30 minutes", "Don't allow"]);
  assert.equal(state.expiresAt - state.startedAt, POLICY_LIMITS.autopilotMinutes * 60_000);
  assert.equal(indicator.at(-1).state, "active");
  await assert.rejects(policy.startAutopilot({ task: "Another", folders }), { code: "AUTOPILOT_ACTIVE" });

  assert.equal(await policy.decide({ kind: "write", scope: { folderId: "f1" } }), "allow");
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f1" }, detail: { command: "npm test" } }), "allow");
  assert.equal(await policy.decide({ kind: "control", scope: { app: "visual studio code" } }), "allow");
  assert.equal(await policy.decide({ kind: "control", scope: { session: true } }), "allow", "it may start a control session");
  assert.equal(await policy.decide({ kind: "observe", scope: { screen: true } }), "allow");
  assert.equal(await policy.decide({ kind: "write", scope: { folderId: "f2" } }), "ask", "another folder");
  assert.equal(await policy.decide({ kind: "control", scope: { app: "Mail" } }), "ask", "another app");
  assert.equal(await policy.decide({ kind: "control", scope: { browser: true } }), "ask", "the browser wasn't given");
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f1" }, detail: { command: "rm -rf node_modules" } }), "ask", "destructive commands still ask");
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f1" }, detail: { command: "git push --force" } }), "ask");
  assert.equal(await policy.decide({ kind: "control", risk: "high", scope: { app: "Visual Studio Code" } }), "ask");
  assert.equal(await policy.decide({ kind: "grant", scope: { folderId: "f1" } }), "ask");
  assert.equal(await policy.decide({ kind: "command", scope: { folderId: "f1", remote: true }, detail: { command: "npm test" } }), "ask");
  assert.equal(await policy.decide({ kind: "send", risk: "never", scope: { folderId: "f1" } }), "deny");

  // confirm: allowed without a dialog and logged; a risky one asks and says why, despite autopilot.
  const before = dialogs.length;
  assert.equal(await policy.confirm({ kind: "command", scope: { folderId: "f1" }, detail: { summary: "Run npm test --token=abc123", command: "npm test --token=abc123" } }, { title: "Run", message: "m", detail: "d", buttons: ["Run", "Cancel"] }), 0);
  assert.equal(dialogs.length, before);
  assert.equal(await policy.confirm({ kind: "command", scope: { folderId: "f1" }, detail: { summary: "Run rm -rf build", command: "rm -rf build" } }, { title: "Run", message: "m", detail: "d", buttons: ["Run", "Cancel"] }), 0);
  assert.equal(dialogs.length, before + 1);
  assert.match(dialogs.at(-1).detail, /Autopilot is on for “Fix the failing tests”, but this asks because it deletes files recursively or by force/);
  const status = policy.autopilot();
  assert.equal(status.actions, 1);
  assert.equal(status.asked, 1);
  assert.deepEqual(status.log.map((entry) => entry.decision), ["you allowed", "allowed"]);
  assert.ok(!JSON.stringify(status.log).includes("abc123"), "secrets don't reach the live log");
  assert.ok(log.some((entry) => entry.kind === "allowed-without-asking" && /autopilot/.test(entry.detail)));
  // Anything the tools record lands in the live log too.
  policy.note({ kind: "write", folder: "project", detail: "src/a.ts" });
  assert.match(policy.autopilot().log[0].detail, /write · project · src\/a\.ts/);
});

test("autopilot ends at once on Stop, when the task finishes or the time is up, and never comes back by itself", async () => {
  const { policy, ended, indicator, log, tick } = policyWith();
  const folders = [{ id: "f1", name: "project", access: "read-write" }];
  await policy.startAutopilot({ task: "Tidy the docs", folders, minutes: 500 });
  assert.equal(policy.autopilot().expiresAt - policy.autopilot().startedAt, POLICY_LIMITS.maxAutopilotMinutes * 60_000, "capped");
  const stop = policy.stopAutopilot({ reason: "stopped" });
  // Synchronously gone: the very next decision asks.
  assert.equal(await policy.decide({ kind: "write", scope: { folderId: "f1" } }), "ask");
  assert.equal((await stop).stopped, true);
  assert.equal(indicator.at(-1).state, "inactive");
  assert.deepEqual(ended, ["stopped"]);
  assert.equal((await policy.stopAutopilot({ reason: "finished" })).stopped, false);

  await policy.startAutopilot({ task: "Tidy the docs", folders, minutes: 5 });
  tick(5 * 60_000);
  assert.equal(await policy.decide({ kind: "write", scope: { folderId: "f1" } }), "ask", "expired");
  assert.equal(policy.autopilot(), null);
  assert.deepEqual(ended, ["stopped", "expired"]);
  for (const reason of ["lock-screen", "suspend", "quit"]) {
    await policy.startAutopilot({ task: "Tidy the docs", folders });
    await policy.stopAutopilot({ reason });
  }
  assert.deepEqual(ended.slice(2), ["lock-screen", "suspend", "quit"]);
  assert.equal(log.filter((entry) => entry.kind === "autopilot-ended").length, 5);
  // Nothing about autopilot is saved with the settings.
  assert.equal((await policy.permissionStatus()).autopilot, null);
});

test("through the tools: risky-only reads the screen and opens the browser without asking, still asks for writes and commands", async () => {
  const shots = [];
  const asked = [];
  const tools = createDesktopTools({
    storePath: path.join(sandbox, `store-${Math.random()}.json`),
    chooseFolder: async () => project,
    confirm: async (request) => { asked.push(request); return 0; },
    home: path.join(sandbox, "home"),
    captureScreen: async () => { shots.push(1); return { permission: "granted", image: "abc", width: 1, height: 1, windows: [] }; },
    browser: { open: async () => undefined, isOpen: () => true, url: () => "https://example.com/", navigate: async (url) => ({ url, title: "", text: "" }), elements: async () => [] },
  });
  await tools.setPermissionMode({ mode: "risky-only" });
  const afterMode = asked.length;
  await tools.captureScreen({ reason: "read the error" });
  assert.equal(asked.length, afterMode, "looking doesn't ask in risky-only");
  assert.equal(shots.length, 1);
  assert.equal((await tools.screenStatus()).state, "inactive", "a look, not a 15-minute session");
  await tools.browserOpen({ url: "https://93.184.216.34/" });
  assert.equal(asked.length, afterMode, "opening HANNAH's browser doesn't ask in risky-only");
  const { folder } = await tools.addFolder({ access: "read" });
  await tools.setAccess({ id: folder.id, access: "read-write" });
  const beforeWrite = asked.length;
  await tools.writeFile({ folderId: folder.id, path: "notes.txt", content: "hi" });
  assert.equal(asked.length, beforeWrite + 1, "writing still asks");
});

test("through the tools: a prefix rule runs matching commands without a dialog; destructive ones ask with no 'always allow'", async () => {
  const { instance, asked } = desktop({ answers: [0, 1] });
  const { folder } = await instance.addFolder({ access: "read" });
  await instance.addPermissionRule({ kind: "command", folderId: folder.id, pattern: "node --version*" });
  const before = asked.length;
  const run = await instance.runCommand({ folderId: folder.id, command: "node --version" });
  assert.equal(run.exitCode, 0);
  assert.equal(asked.length, before, "the rule covered it");
  // Destructive: asks even with a rule in place, and offers no "always allow". Answer 1 is Cancel here.
  await assert.rejects(instance.runCommand({ folderId: folder.id, command: "rm -rf nothing-here" }), /declined/);
  assert.deepEqual(asked.at(-1).buttons, ["Run once", "Cancel"]);
  assert.match(asked.at(-1).detail, /always asks before this one: it deletes files recursively or by force/);
});

test("through the tools: autopilot covers its folder's writes and commands, asks elsewhere, and logs every action", async () => {
  const { instance, asked } = desktop();
  const { folder } = await instance.addFolder({ access: "read" });
  await instance.setAccess({ id: folder.id, access: "read-write" });
  const { folder: second } = await instance.addFolder({ access: "read" });
  await assert.rejects(instance.startAutopilot({ task: "Write notes", folders: ["no-such-folder"] }), { code: "NO_FOLDER" });
  await assert.rejects(instance.startAutopilot({ task: "Write notes", apps: ["1Password"] }), { code: "REFUSED_APP" });
  const started = await instance.startAutopilot({ task: "Write notes", folders: ["project"] });
  assert.deepEqual(started.folders, ["project"]);
  const before = asked.length;
  await instance.writeFile({ folderId: folder.id, path: "auto.txt", content: "written on autopilot" });
  assert.equal(await readFile(path.join(project, "auto.txt"), "utf8"), "written on autopilot");
  const run = await instance.runCommand({ folderId: folder.id, command: "node --version" });
  assert.equal(run.exitCode, 0);
  assert.equal(asked.length, before, "no dialogs inside the scope");
  await instance.runCommand({ folderId: second.id, command: "node --version" });
  assert.equal(asked.length, before + 1, "another folder asks");
  assert.match(asked.at(-1).detail, /outside what you gave the task/);
  const status = await instance.permissionStatus();
  const lines = status.autopilot.log.map((entry) => `${entry.decision} ${entry.detail}`).join("\n");
  assert.match(lines, /allowed Create auto\.txt in project/);
  assert.match(lines, /done write · project · auto\.txt/);
  assert.match(lines, /done command · project · node --version/);
  await instance.stopAutopilot({ reason: "stopped" });
  await instance.writeFile({ folderId: folder.id, path: "after.txt", content: "asked" });
  assert.equal(asked.length, before + 2, "after Stop, writes ask again");
  const { activity } = await instance.recentActivity();
  assert.ok(activity.some((entry) => entry.kind === "autopilot-started"));
  assert.ok(activity.some((entry) => entry.kind === "autopilot-ended" && /^stopped/.test(entry.detail)));
});

test("through the tools: on autopilot the browser's delete buttons and local pages still ask", async () => {
  const page = { url: "https://example.com/", title: "Example", text: "", elements: [] };
  const elements = { e1: { ref: "e1", role: "button", name: "Delete account" }, e2: { ref: "e2", role: "button", name: "Post comment" } };
  const fakeBrowser = { open: async () => undefined, isOpen: () => true, url: () => page.url, navigate: async () => page, elements: async () => [], describe: async (ref) => elements[ref], click: async () => page, close: () => undefined };
  const { instance, asked } = desktop({ browser: fakeBrowser });
  await instance.startAutopilot({ task: "Comment on the post", browser: true });
  const before = asked.length;
  await instance.browserOpen({ url: "https://93.184.216.34/" });
  await instance.browserClick({ ref: "e2" });
  assert.equal(asked.length, before, "opening the browser and posting are inside the scope");
  await instance.browserClick({ ref: "e1" });
  assert.equal(asked.length, before + 1, "a delete button asks");
  await instance.browserOpen({ url: "http://192.168.1.20/" });
  assert.equal(asked.length, before + 2, "a local-network page asks");
});

test("through control: autopilot starts the session itself, acts in its apps, asks in others and in terminals, and ends the session with it", async () => {
  const app = { name: "TextEdit", bundleId: "com.apple.TextEdit", pid: 501 };
  let front = app;
  const observation = () => ({ ok: true, app: front, window: { index: 0, title: "Untitled", frame: { x: 0, y: 0, width: 800, height: 600 } }, windows: [{ index: 0, title: "Untitled" }], focused: { role: "AXTextArea", label: "Document" }, dialogs: [], errors: [], text: "", elements: [{ path: "0.1", role: "AXTextArea", label: "Document", value: "" }, { path: "0.2", role: "AXButton", label: "Bold" }] });
  const adapter = { platform: "darwin", available: true, status: async () => ({ accessibility: true }), observe: async () => observation(), frontmost: async () => observation(), act: async () => ({ ok: true }), running: async () => ({ apps: [app] }) };
  const { policy, dialogs, hooks, now } = policyWith();
  const tools = createControlTools({ adapter, confirm: async (dialog) => { dialogs.push(dialog); return 0; }, policy, record: async (entry) => policy.note(entry), ownPid: 999, neverPress: NEVER_PRESS, askBeforePress: ASK_BEFORE_PRESS, now, sleep: async () => {} });
  hooks.onEnd = (reason) => tools.endAutopilotControl(reason);
  await policy.startAutopilot({ task: "Write a note", apps: ["TextEdit"], minutes: 20 });
  const before = dialogs.length;
  const session = await tools.startControl({ reason: "write a note", minutes: 30 });
  assert.equal(session.state, "controlling");
  assert.equal(session.autopilot, true);
  assert.ok(session.expiresAt <= policy.autopilot().expiresAt, "no longer than autopilot");
  const task = await tools.startControlTask({ request: "Write a note", plan: ["type"] });
  let seen = await tools.observeScreen({ taskId: task.id });
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "0.1", text: "hello" });
  assert.equal(dialogs.length, before, "typing in the app autopilot was given doesn't ask");
  front = { name: "Terminal", bundleId: "com.apple.Terminal", pid: 502 };
  seen = await tools.observeScreen({ taskId: task.id });
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2" });
  assert.equal(dialogs.length, before + 1, "a terminal always asks");
  front = { name: "Notes", bundleId: "com.apple.Notes", pid: 503 };
  seen = await tools.observeScreen({ taskId: task.id });
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2" });
  assert.equal(dialogs.length, before + 2, "an app outside the task asks");
  assert.match(dialogs.at(-1).detail, /isn't one of the apps you gave this task/);
  await policy.stopAutopilot({ reason: "stopped" });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal((await tools.controlStatus()).session.state, "inactive", "the session autopilot started ended with it");
});

test("commands that reach other apps, system settings or another repository always ask; git's own options don't hide a force-push", () => {
  for (const command of [
    "osascript -e 'tell application \"System Settings\" to activate'", "open -a 1Password", "open x-apple.systempreferences:com.apple.preference.security",
    "defaults write com.apple.screensaver askForPassword 0", "killall Dock", "npx rimraf dist",
    "git -C sub push -f", "git --no-pager push --force", "git -C /Users/me/other status", "git --git-dir=../other/.git log",
    "git -c alias.x=!touch x", "git -c core.sshCommand=evil fetch",
  ]) {
    assert.ok(destructiveCommand(command), `${command} should always ask`);
  }
  for (const command of ["git -C sub status", "git --no-pager log", "python script.py", "node build.js"]) {
    assert.equal(destructiveCommand(command), null, `${command} shouldn't be destructive`);
  }
});

test("autopilot: a Stop that lands while an allowed action is still being logged makes that action ask", async () => {
  const { policy, dialogs, log } = policyWith({ answers: [0, 1] });
  await policy.startAutopilot({ task: "Fix the tests", folders: [{ id: "f1", name: "project", access: "read-write" }] });
  const dialog = { title: "Write", message: "m", detail: "d", buttons: ["Write", "Cancel"] };
  // Stop arrives while the allowed action is being written to the activity log.
  const record = log.push.bind(log);
  log.push = (entry) => { if (entry.kind === "allowed-without-asking") void policy.stopAutopilot({ reason: "stopped" }); return record(entry); };
  const before = dialogs.length;
  assert.equal(await policy.confirm({ kind: "write", scope: { folderId: "f1" }, detail: { summary: "Create a.txt" } }, dialog), 1, "the person answered Cancel");
  assert.equal(dialogs.length, before + 1, "it asked instead of running");
  assert.equal(policy.autopilot(), null);
});

test("autopilot given only folders doesn't cover looking at the screen", async () => {
  const { policy } = policyWith();
  await policy.startAutopilot({ task: "Fix the tests", folders: [{ id: "f1", name: "project", access: "read-write" }] });
  assert.equal(await policy.decide({ kind: "observe", scope: { screen: true } }), "ask");
  await policy.stopAutopilot({});
  await policy.startAutopilot({ task: "Write a note", apps: ["TextEdit"] });
  assert.equal(await policy.decide({ kind: "observe", scope: { screen: true } }), "allow");
});

test("through the tools: on autopilot, a workflow's writes and commands in the same folder still ask, with no 'always allow'", async () => {
  const { instance, asked } = desktop();
  const { folder } = await instance.addFolder({ access: "read" });
  await instance.setAccess({ id: folder.id, access: "read-write" });
  await instance.startAutopilot({ task: "Write notes", folders: [folder.id] });
  const before = asked.length;
  await instance.writeFile({ folderId: folder.id, path: "mine.txt", content: "from the chat" });
  assert.equal(asked.length, before, "the person's own task runs inside the scope");
  await instance.writeFile({ folderId: folder.id, path: "theirs.txt", content: "from a workflow", origin: "workflow" });
  assert.equal(asked.length, before + 1, "a workflow's write asks");
  await instance.runCommand({ folderId: folder.id, command: "node --version", origin: "workflow" });
  assert.equal(asked.length, before + 2, "a workflow's command asks");
  assert.deepEqual(asked.at(-1).buttons, ["Run once", "Cancel"]);
  await instance.stopAutopilot({});
  await rm(path.join(project, "mine.txt"), { force: true });
  await rm(path.join(project, "theirs.txt"), { force: true });
});

test("through control: on autopilot, a teammate's control session still asks to start, and its risky actions ask in the granted apps", async () => {
  const app = { name: "TextEdit", bundleId: "com.apple.TextEdit", pid: 501 };
  const observation = () => ({ ok: true, app, window: { index: 0, title: "Untitled", frame: { x: 0, y: 0, width: 800, height: 600 } }, windows: [{ index: 0, title: "Untitled" }], focused: { role: "AXTextArea", label: "Document" }, dialogs: [], errors: [], text: "", elements: [{ path: "0.1", role: "AXTextArea", label: "Document", value: "" }, { path: "0.2", role: "AXButton", label: "Send" }] });
  const adapter = { platform: "darwin", available: true, status: async () => ({ accessibility: true }), observe: async () => observation(), frontmost: async () => observation(), act: async () => ({ ok: true }), running: async () => ({ apps: [app] }) };
  const { policy, dialogs, now } = policyWith();
  const tools = createControlTools({ adapter, confirm: async (dialog) => { dialogs.push(dialog); return 0; }, policy, record: async (entry) => policy.note(entry), ownPid: 999, neverPress: NEVER_PRESS, askBeforePress: ASK_BEFORE_PRESS, now, sleep: async () => {} });
  await policy.startAutopilot({ task: "Write a note", apps: ["TextEdit"] });
  const before = dialogs.length;
  const session = await tools.startControl({ reason: "a teammate's task", remote: true });
  assert.equal(dialogs.length, before + 1, "the teammate's session asked");
  assert.equal(session.autopilot, undefined);
  const task = await tools.startControlTask({ request: "Send it", plan: ["press Send"] });
  const seen = await tools.observeScreen({ taskId: task.id });
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2" });
  assert.equal(dialogs.length, before + 2, "pressing Send in a granted app still asks for a teammate");
  await tools.stopControl({});
  await policy.stopAutopilot({});
});

test("MCP tools map onto the policy: always-allow is a rule for one tool; autopilot covers a server only if its scope names it; high risk asks; never is refused", async () => {
  const { policy, dialogs } = policyWith();
  const create = { kind: "mcp", scope: { server: "GitHub", serverId: "github", tool: "create_issue" }, detail: { summary: "Use create_issue from GitHub" } };
  await policy.allowMcpTool({ serverId: "github", server: "GitHub", tool: "create_issue" });
  assert.equal(await policy.decide(create), "allow");
  assert.equal(await policy.decide({ ...create, scope: { ...create.scope, tool: "close_issue" } }), "ask", "the rule is for that one tool");
  assert.equal(await policy.decide({ ...create, scope: { ...create.scope, remote: true } }), "ask", "a workflow's call never runs on an earlier yes");
  assert.equal(await policy.decide({ ...create, risk: "high" }), "ask", "a tool that always asks ignores the rule");
  assert.deepEqual(await policy.mcpToolRules(), [{ serverId: "github", tool: "create_issue" }]);
  const rule = (await policy.permissionStatus()).rules.find((item) => item.kind === "mcp-tool");
  assert.equal(rule.server, "GitHub");
  await policy.removePermissionRule({ id: rule.id });
  assert.equal(await policy.decide(create), "ask", "removed in Settings: asks again");

  const folders = [{ id: "f1", name: "project", access: "read-write" }];
  await policy.startAutopilot({ task: "Triage issues", folders });
  assert.doesNotMatch(dialogs.at(-1).detail, /MCP tools: GitHub/);
  assert.equal(await policy.decide(create), "ask", "autopilot without the server in its scope");
  await policy.stopAutopilot({ reason: "finished" });
  await policy.startAutopilot({ task: "Triage issues", servers: ["GitHub"] });
  assert.match(dialogs.at(-1).detail, /MCP tools: GitHub/);
  assert.match(dialogs.at(-1).detail, /MCP tools their server marks destructive/);
  assert.equal(await policy.decide(create), "allow", "the server is in autopilot's scope");
  assert.equal(await policy.decide({ ...create, scope: { ...create.scope, server: "Linear", serverId: "linear" } }), "ask", "another server");
  assert.equal(await policy.decide({ ...create, risk: "high", detail: { why: "its server marks it destructive" } }), "ask", "destructiveHint asks on autopilot");
  assert.equal(await policy.decide({ ...create, risk: "never" }), "deny", "CAPTCHAs and codes are never called");
  assert.equal(await policy.decide({ ...create, scope: { ...create.scope, remote: true } }), "ask", "a workflow's call asks on autopilot");
  assert.deepEqual(await policy.confirmDetailed(create, { title: "t", message: "m", detail: "d", buttons: ["Allow Once", "Don't Allow"] }), { choice: 0, by: "autopilot" });
});

test("Stop while the autopilot dialog is open: autopilot stays off", async () => {
  const store = { folders: [], allowedCommands: [] };
  const policy = createPolicy({
    load: async () => store, save: async () => undefined, record: async () => undefined,
    // The person presses Stop (or the emergency shortcut) while the dialog is still up, then "Allow".
    confirm: async () => { await policy.stopAutopilot({ reason: "emergency-stop" }); return 0; },
  });
  await assert.rejects(policy.startAutopilot({ task: "Fix the tests", folders: [{ id: "f1", name: "project", access: "read-write" }] }), { code: "STOPPED" });
  assert.equal(policy.autopilot(), null);
});
