// Rules for computer control (electron/dist/control.mjs), with a stand-in
// adapter that keeps a tiny window: what's checked here is when HANNAH may act,
// what asks first, what's refused, and how actions are verified and recorded.
// The real macOS adapter is exercised by scripts/macos-control-check.mjs. The
// Linux adapter is tested here with a fake execFile, and its Python helper by
// client/native/linux-control/test_hannah_atspi_control.py with a fake Atspi;
// neither has been run against a real GNOME session (unverified). The Windows
// adapter is tested here with a fake execFile too; its PowerShell helper runs
// against Notepad only on CI's Windows runner (scripts/windows-control-check.mjs).
import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { ASK_EVERY_ACTION, ASK_EVERY_PROCESS, ASK_EVERY_WINDOW, asciiJson, CONTROL_ACTIONS, createControlTools, createLinuxAdapter, createPlatformAdapter, createUnsupportedAdapter, createWindowsAdapter, HUMAN_CHECK, linuxSessionType, NEVER_CONTROL, NEVER_CONTROL_WINDOW, riskyKey, windowsPowerShellPath } from "./electron/dist/control.mjs";
import { ASK_BEFORE_PRESS, NEVER_PRESS } from "./electron/dist/core.mjs";
import { createPolicy } from "./electron/dist/policy.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));
const clientRoot = path.resolve(here, "..", "..");

function world() {
  const state = {
    trusted: true,
    app: { name: "TextEdit", bundleId: "com.apple.TextEdit", pid: 501 },
    title: "Untitled",
    field: "",
    focused: "doc",
    buttons: [{ label: "Send" }, { label: "Pay now" }, { label: "Bold" }],
    secure: false,
    changeNext: null, // make the element at a path something else (the UI changed)
    calls: [],
  };
  const observe = () => ({
    ok: true,
    app: state.app,
    window: { index: 0, title: state.title, frame: { x: 0, y: 0, width: 800, height: 600 } },
    windows: [{ index: 0, title: state.title, minimized: false }],
    focused: state.focused === "doc" ? { role: "AXTextArea", label: "Document" } : { role: "AXButton", label: state.focused },
    dialogs: [], errors: [], text: state.field,
    elements: [
      { path: "0.1", role: "AXTextArea", label: "Document", value: state.field, focused: state.focused === "doc", frame: { x: 10, y: 50, width: 700, height: 500 } },
      ...state.buttons.map((button, index) => ({ path: `0.2.${index}`, role: "AXButton", ...button, actions: ["AXPress"], frame: { x: 10 + index * 60, y: 10, width: 50, height: 20 } })),
      { path: "0.3", role: "AXSecureTextField", secure: true, frame: { x: 600, y: 10, width: 100, height: 20 } },
    ],
    fingerprint: `${state.title}|${state.field}|${state.focused}`,
  });
  const adapter = {
    platform: "darwin",
    available: true,
    status: async () => ({ accessibility: state.trusted, screenRecording: true, frontmost: state.app }),
    requestAccess: async () => ({ accessibility: state.trusted }),
    observe: async () => observe(),
    frontmost: async () => observe(),
    running: async () => ({ apps: [state.app, { name: "Terminal", bundleId: "com.apple.Terminal", pid: 502, active: false }, { name: "1Password", bundleId: "com.1password.1password", pid: 503 }] }),
    activate: async ({ pid }) => ({ frontmost: pid === state.app.pid }),
    quit: async () => ({}),
    window: async () => ({ windows: [{ index: 0, title: state.title, minimized: false }] }),
    act: async (command, options) => {
      state.calls.push({ command, options });
      if (state.changeNext) { const error = new Error(state.changeNext); error.code = "CHANGED"; state.changeNext = null; throw error; }
      if (command === "set-value") state.field = options.value;
      if (command === "type") state.field += options.text;
      if (command === "focus") state.focused = "doc";
      // Pressing "Bold" changes nothing visible in this stand-in.
      return { ok: true };
    },
  };
  return { state, adapter };
}

function setup({ answers = [], platformAdapter, storePath, confirm } = {}) {
  const { state, adapter } = world();
  const dialogs = [];
  const log = [];
  let clock = 1_000_000;
  const tools = createControlTools({
    adapter: platformAdapter || adapter,
    confirm: async (request) => { dialogs.push(request); return confirm ? confirm(request) : answers.length ? answers.shift() : 0; },
    record: async (entry) => { log.push(entry); },
    storePath,
    ownPid: 999,
    neverPress: NEVER_PRESS,
    askBeforePress: ASK_BEFORE_PRESS,
    now: () => clock,
    sleep: async () => {},
  });
  return { tools, state, dialogs, log, tick: (ms) => { clock += ms; } };
}

test("nothing happens without a session the person started; declining or missing permission stops it", async () => {
  const { tools, state, dialogs } = setup({ answers: [1] });
  await assert.rejects(tools.observeScreen({}), { code: "NO_SESSION" });
  await assert.rejects(tools.startControl({ reason: "edit my note" }), { code: "DENIED" });
  assert.match(dialogs[0].detail, /never types passwords/);
  state.trusted = false;
  await assert.rejects(tools.startControl({ reason: "edit my note" }), { code: "ACCESSIBILITY_PERMISSION" });
  assert.equal((await tools.controlStatus()).session.state, "inactive");
});

test("acts only on the latest, fresh observation, with the observed element's identity checked by the adapter", async () => {
  const { tools, state, tick } = setup();
  await tools.startControl({ reason: "write a note" });
  const task = await tools.startControlTask({ request: "Write hello in TextEdit", plan: ["observe", "set text", "verify"] });
  const seen = await tools.observeScreen({ taskId: task.id });
  assert.equal(seen.app.name, "TextEdit");
  assert.ok(seen.elements.some((element) => element.secure && element.value === undefined), "password fields are listed without a value");
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: "old", action: "press", path: "0.2.2" }), { code: "STALE" });
  tick(31_000);
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2.2" }), { code: "STALE" });
  const fresh = await tools.observeScreen({ taskId: task.id });
  // The model can't name a different element: the expectation comes from the observation.
  await tools.controlAct({ taskId: task.id, observationId: fresh.observationId, action: "press", path: "0.2.2", expect: { role: "AXWindow", label: "anything" } });
  assert.deepEqual(state.calls.at(-1).options.expect, { role: "AXButton", label: "Bold" });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: (await tools.observeScreen({})).observationId, action: "press", path: "9.9" }), { code: "NO_ELEMENT" });
  // The interface changed between looking and acting: stop, recorded as failed.
  state.changeNext = "The interface changed.";
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: (await tools.observeScreen({})).observationId, action: "press", path: "0.2.2" }), { code: "CHANGED" });
  const { tasks } = await tools.controlTasks();
  assert.equal(tasks[0].actions.at(-1).status, "failed");
});

test("an action is confirmed only by the app's new state; a task completes only after a confirmed action", async () => {
  const { tools } = setup();
  await tools.startControl({ reason: "write a note" });
  const task = await tools.startControlTask({ request: "Write hello", plan: ["set text"] });
  let seen = await tools.observeScreen({ taskId: task.id });
  const pressed = await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2.2" });
  assert.equal(pressed.status, "action-attempted", "nothing changed, so it isn't confirmed");
  await assert.rejects(tools.finishControlTask({ taskId: task.id, status: "completed" }), { code: "UNVERIFIED" });
  seen = await tools.observeScreen({ taskId: task.id });
  const set = await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "0.1", text: "hello" });
  assert.equal(set.status, "action-confirmed");
  assert.match(set.verification.evidence, /holds the text/);
  assert.ok(set.observationId && set.observationId !== seen.observationId, "a fresh observation comes back");
  const done = await tools.finishControlTask({ taskId: task.id, status: "completed", summary: "The document says hello." });
  assert.equal(done.status, "completed");
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: set.observationId, action: "press", path: "0.2.2" }), { code: "TASK_FINISHED" });
});

test("asks before sending, refuses paying and password fields, asks once per app before typing, every time in a terminal", async () => {
  // Answers: start the session, allow the first Send, decline the second.
  const { tools, state, dialogs } = setup({ answers: [0, 0, 1] });
  await tools.startControl({ reason: "reply" });
  const task = await tools.startControlTask({ request: "Reply", plan: ["send"] });
  let seen = await tools.observeScreen({ taskId: task.id });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2.1" }), { code: "REFUSED" }, "Pay now is never pressed");
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "0.3", text: "hunter2" }), { code: "SECURE_FIELD" });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "click", x: 650, y: 20 }), { code: "SECURE_FIELD" }, "a click on a password field is refused too");
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "click", x: 5000, y: 20 }), { code: "OUTSIDE_WINDOW" });
  // "Send" asks: the first answer (0) allows it, the second (1) declines.
  const before = dialogs.length;
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2.0" });
  assert.match(dialogs[before].detail, /send, delete/);
  seen = await tools.observeScreen({ taskId: task.id });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2.0" }), { code: "DENIED" });
  assert.equal((await tools.controlTasks()).tasks[0].actions.at(-1).status, "denied");
  // Typing: asked once for TextEdit, then not again.
  seen = await tools.observeScreen({ taskId: task.id });
  const asked = dialogs.length;
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "type", text: "hi" });
  seen = await tools.observeScreen({ taskId: task.id });
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "type", text: " there" });
  assert.equal(dialogs.length, asked + 1);
  assert.equal(state.field, "hi there");
  // In a terminal every action asks.
  state.app = { name: "Terminal", bundleId: "com.apple.Terminal", pid: 502 };
  seen = await tools.observeScreen({ taskId: task.id });
  const terminalAsked = dialogs.length;
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "key", key: "return" });
  assert.equal(dialogs.length, terminalAsked + 1);
  assert.match(dialogs.at(-1).detail, /can run commands/);
});

test("never HANNAH's own windows, security prompts or password managers", async () => {
  const { tools, state } = setup();
  await tools.startControl({ reason: "help" });
  state.app = { name: "HANNAH", bundleId: "com.hannah.companion", pid: 999 };
  await assert.rejects(tools.observeScreen({}), { code: "REFUSED_APP" });
  state.app = { name: "SecurityAgent", bundleId: "com.apple.SecurityAgent", pid: 77 };
  await assert.rejects(tools.observeScreen({}), { code: "REFUSED_APP" });
  await assert.rejects(tools.focusApp({ app: "1Password" }), { code: "REFUSED_APP" });
  assert.ok(!(await tools.runningApps()).apps.some((app) => app.name === "1Password"));
});

test("coordinates and keys go nowhere if the app in front changed since HANNAH looked", async () => {
  const { tools, state } = setup();
  await tools.startControl({ reason: "help" });
  const task = await tools.startControlTask({ request: "Bold", plan: ["click"] });
  const seen = await tools.observeScreen({ taskId: task.id });
  state.title = "Another document";
  const callsBefore = state.calls.length;
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "click", x: 135, y: 15 }), { code: "CHANGED" });
  assert.equal(state.calls.length, callsBefore, "nothing was clicked");
});

test("keys that quit, close or delete ask; signing out and Force Quit are refused", () => {
  assert.deepEqual(riskyKey("q", ["cmd"]), { ask: true, why: "quits the app" });
  assert.deepEqual(riskyKey("w", ["command"]), { ask: true, why: "closes the window or tab" });
  assert.equal(riskyKey("q", ["cmd", "shift"]).refuse, true);
  assert.equal(riskyKey("escape", ["cmd", "option"]).refuse, true);
  assert.equal(riskyKey("s", ["cmd"]), null);
});

test("the emergency stop ends control, cancels the task, and drops an action waiting for approval", async () => {
  const dir = mkdtempSync(path.join(tmpdir(), "hannah-control-"));
  const storePath = path.join(dir, "control-tasks.json");
  // The "Send" approval stays open until the test answers it.
  let answerSend = null;
  const { tools, state, log } = setup({ storePath, confirm: (request) => (request.title === "Let HANNAH do this?" ? new Promise((resolve) => { answerSend = resolve; }) : 0) });
  await tools.startControl({ reason: "send a message" });
  const task = await tools.startControlTask({ request: "Send it", plan: ["press Send"] });
  const seen = await tools.observeScreen({ taskId: task.id });
  const pending = tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2.0" });
  while (!answerSend) await new Promise((resolve) => setImmediate(resolve));
  assert.equal((await tools.controlTasks()).tasks[0].status, "waiting-approval");
  // Stop while the dialog is open: even a yes afterwards doesn't act.
  await tools.stopControl({ emergency: true });
  answerSend(0);
  await assert.rejects(pending, { code: "STOPPED" });
  assert.ok(!state.calls.some((call) => call.command === "press"), "nothing was pressed");
  const saved = JSON.parse(readFileSync(storePath, "utf8")).tasks[0];
  assert.equal(saved.status, "cancelled");
  assert.match(saved.failure, /emergency stop/);
  assert.ok(log.some((entry) => entry.kind === "control-stopped" && entry.detail === "emergency-stop"));
  await assert.rejects(tools.observeScreen({}), { code: "NO_SESSION" });
});

test("Windows, and Linux without its helper, say control isn't available instead of pretending", async () => {
  for (const platform of ["win32", "linux"]) {
    const { tools } = setup({ platformAdapter: createUnsupportedAdapter(platform) });
    const status = await tools.controlStatus();
    assert.equal(status.available, false);
    assert.match(status.reason, platform === "win32" ? /UI Automation/ : /AT-SPI/);
    await assert.rejects(tools.startControl({ reason: "x" }), { code: "UNSUPPORTED" });
  }
  // createPlatformAdapter picks the Linux helper only when the file is in this build.
  const missing = createPlatformAdapter({ platform: "linux", helperPath: "/opt/HANNAH/resources/linux-control/hannah_atspi_control.py", exists: () => false });
  assert.equal(missing.available, false);
  assert.match(missing.reason, /AT-SPI/);
  assert.equal(createPlatformAdapter({ platform: "linux" }).available, false);
  const present = createPlatformAdapter({ platform: "linux", helperPath: "/h.py", exists: () => true, env: { XDG_SESSION_TYPE: "wayland" } });
  assert.equal(present.platform, "linux");
  assert.equal(present.available, true);
  // The same on Windows: the UI Automation helper only when the script is in this build.
  const noScript = createPlatformAdapter({ platform: "win32", helperPath: "C:\\HANNAH\\resources\\windows-control\\hannah_uia_control.ps1", exists: () => false });
  assert.equal(noScript.available, false);
  assert.match(noScript.reason, /Windows UI Automation helper/);
  const windows = createPlatformAdapter({ platform: "win32", helperPath: "C:\\h.ps1", exists: () => true, env: { SystemRoot: "C:\\Windows" } });
  assert.equal(windows.platform, "win32");
  assert.equal(windows.available, true);
});

test("CAPTCHAs, passkeys and verification codes are never pressed, clicked, filled or typed into", async () => {
  const { tools, state } = setup();
  state.buttons = [{ label: "I'm not a robot" }, { label: "Sign in with a passkey" }, { label: "Bold" }];
  await tools.startControl({ reason: "sign in" });
  const task = await tools.startControlTask({ request: "Sign in", plan: ["press"] });
  let seen = await tools.observeScreen({ taskId: task.id });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2.0" }), { code: "HUMAN_CHECK" });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "click", x: 85, y: 15 }), { code: "HUMAN_CHECK" });
  state.buttons = [{ label: "Verification code" }];
  seen = await tools.observeScreen({ taskId: task.id });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "0.2.0", text: "123456" }), { code: "HUMAN_CHECK" });
  assert.equal(state.calls.length, 0, "the helper was never asked");
  for (const text of ["Enter the 6-digit one-time code", "Two-factor authentication", "Use your security key", "hCaptcha"]) assert.match(text, HUMAN_CHECK);
  for (const text of ["Bold", "Send", "Photos", "Copy", "Code review", "Source code"]) assert.doesNotMatch(text, HUMAN_CHECK);
});

test("an unlabelled one-time-code or CAPTCHA field is caught by its placeholder, description, value or the page", async () => {
  const { tools, state } = setup();
  state.buttons = [
    { role: "AXTextField", placeholder: "Enter the 6-digit code" },
    { role: "AXTextField", description: "hCaptcha response" },
    { role: "AXTextField", value: "One-time password" },
    { label: "Cancel" },
  ];
  await tools.startControl({ reason: "sign in" });
  const task = await tools.startControlTask({ request: "Sign in", plan: ["set-value"] });
  let seen = await tools.observeScreen({ taskId: task.id });
  assert.equal(seen.elements.find((item) => item.path === "0.2.0").placeholder, "Enter the 6-digit code", "the model sees the placeholder");
  for (const path of ["0.2.0", "0.2.1", "0.2.2"]) {
    await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path, text: "123456" }), { code: "HUMAN_CHECK" }, path);
    await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path }), { code: "HUMAN_CHECK" }, path);
  }
  // A window that asks for a code: a click on nothing observed, or typing into an unnamed field, is refused.
  state.title = "Two-factor authentication";
  state.buttons = [{ label: "Cancel" }];
  state.focused = "";
  seen = await tools.observeScreen({ taskId: task.id });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "click", x: 790, y: 590 }), { code: "HUMAN_CHECK" });
  assert.equal(state.calls.length, 0, "the helper was never asked");
  // Pressing a labelled, ordinary button in that window is still allowed.
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.2.0" });
  assert.equal(state.calls.length, 1);
});

test("the desktop's own security prompts and keyrings on Linux are never controlled", () => {
  const refused = (app) => NEVER_CONTROL.some((rule) => rule.test(app));
  assert.ok(refused({ name: "gnome-shell", bundleId: "gnome-shell" }), "polkit and lock-screen prompts live in the shell");
  assert.ok(refused({ name: "Passwords and Keys", bundleId: "seahorse" }));
  assert.ok(refused({ name: "gcr-prompter", bundleId: "gcr-prompter" }));
  assert.ok(refused({ name: "pinentry", bundleId: "pinentry-gnome3" }));
  assert.ok(!refused({ name: "gnome-text-editor", bundleId: "gnome-text-editor" }));
  assert.ok(ASK_EVERY_ACTION.test("ptyxis") && ASK_EVERY_ACTION.test("gnome-control-center"));
});

// ----- Linux: the AT-SPI helper through a fake execFile (no Python, no desktop) -----

/** A fake execFile: records each call and answers with `reply(command, options)` (an answer object, or { processError, stdout }). */
function fakeExec(reply) {
  const calls = [];
  const execFile = (file, args, options, callback) => {
    const call = { file, args, options, stdin: "" };
    calls.push(call);
    return {
      stdin: {
        end(text) {
          call.raw = text;
          call.stdin = JSON.parse(text);
          const answer = reply(args.at(-1), call.stdin);
          setImmediate(() => {
            if (answer?.processError || answer?.stdout !== undefined) callback(answer.processError || null, answer.stdout ?? "", "");
            else callback(answer.ok ? null : Object.assign(new Error("exit 1"), { code: 1 }), `${JSON.stringify(answer)}\n`, "");
          });
        },
      },
    };
  };
  return { execFile, calls };
}

test("the Linux adapter runs the helper with the system Python, isolated, one command per process", async () => {
  const { execFile, calls } = fakeExec((command) => (command === "status" ? { ok: true, platform: "linux", accessibility: true, sessionType: "wayland" } : { ok: true, apps: [] }));
  const adapter = createLinuxAdapter({ helperPath: "/opt/HANNAH/resources/linux-control/hannah_atspi_control.py", execFile, env: { XDG_SESSION_TYPE: "wayland" } });
  const status = await adapter.status();
  assert.equal(status.accessibility, true);
  assert.equal(calls[0].file, "/usr/bin/python3");
  assert.deepEqual(calls[0].args, ["-I", "/opt/HANNAH/resources/linux-control/hannah_atspi_control.py", "status"]);
  assert.equal(calls[0].options.timeout, 15_000);
  await adapter.observe({ pid: 42, maxNodes: 100 });
  assert.equal(calls[1].args.at(-1), "observe");
  assert.deepEqual(calls[1].stdin, { pid: 42, maxNodes: 100 });
});

test("the Linux adapter turns helper errors, a missing Python and timeouts into clear errors", async () => {
  const errorExec = fakeExec(() => ({ ok: false, code: "CHANGED", error: "The interface changed." }));
  await assert.rejects(createLinuxAdapter({ helperPath: "/h.py", execFile: errorExec.execFile }).act("press", { path: "1.2" }), { code: "CHANGED", message: "The interface changed." });
  const missing = fakeExec(() => ({ processError: Object.assign(new Error("spawn /usr/bin/python3 ENOENT"), { code: "ENOENT" }) }));
  await assert.rejects(createLinuxAdapter({ helperPath: "/h.py", execFile: missing.execFile }).status(), { code: "UNAVAILABLE", message: /Python 3/ });
  const slow = fakeExec(() => ({ processError: Object.assign(new Error("killed"), { killed: true, signal: "SIGTERM" }) }));
  await assert.rejects(createLinuxAdapter({ helperPath: "/h.py", execFile: slow.execFile, timeoutMs: 50 }).observe({}), { code: "TIMEOUT" });
  assert.equal(slow.calls[0].options.timeout, 50);
  const garbage = fakeExec(() => ({ processError: Object.assign(new Error("exit 2"), { code: 2 }), stdout: "Traceback (most recent call last):" }));
  await assert.rejects(createLinuxAdapter({ helperPath: "/h.py", execFile: garbage.execFile }).running(), { code: "FAILED" });
});

/** A Linux desktop behind the fake helper: a text editor with a field, a button and a password field. */
function linuxDesktop({ env = { XDG_SESSION_TYPE: "wayland", WAYLAND_DISPLAY: "wayland-0" }, accessibility = true } = {}) {
  const state = { field: "", pressed: 0 };
  const observation = () => ({
    ok: true,
    app: { name: "gnome-text-editor", bundleId: "gnome-text-editor", pid: 42, active: true },
    window: { index: 1, title: "Notes", active: true },
    windows: [{ index: 1, title: "Notes", minimized: false }],
    focused: { role: "text", label: "Body" },
    dialogs: [], errors: [], text: state.field,
    elements: [
      { path: "1.0", role: "text", label: "Body", value: state.field, focused: true },
      { path: "1.1", role: "push button", label: "Bold", actions: ["click"] },
      { path: "1.2", role: "password text", label: "Password", secure: true },
    ],
    fingerprint: `${state.field}|${state.pressed}`,
  });
  const { execFile, calls } = fakeExec((command, options) => {
    if (command === "status") return accessibility ? { ok: true, platform: "linux", accessibility: true, sessionType: "wayland", input: false } : { ok: true, platform: "linux", accessibility: false, reason: "The AT-SPI accessibility libraries for Python (python3-gi and gir1.2-atspi-2.0) aren't installed." };
    if (command === "observe" || command === "frontmost") return observation();
    if (command === "running") return { ok: true, apps: [{ name: "gnome-text-editor", bundleId: "gnome-text-editor", pid: 42, active: true }] };
    if (command === "set-value") {
      // The helper refuses password fields itself too.
      if (options.path === "1.2") return { ok: false, code: "SECURE_FIELD", error: "HANNAH never types into password fields." };
      state.field = options.value;
      return { ok: true, value: options.value };
    }
    if (command === "press") { state.pressed += 1; return { ok: true, action: "click" }; }
    return { ok: false, code: "INPUT_UNAVAILABLE", error: "refused by the helper" };
  });
  return { state, calls, adapter: createLinuxAdapter({ helperPath: "/h.py", execFile, env }) };
}

test("on Linux, element actions go through the helper and the usual rules; password fields are refused", async () => {
  const { state, calls, adapter } = linuxDesktop();
  const { tools, dialogs } = setup({ platformAdapter: adapter });
  const status = await tools.controlStatus();
  assert.equal(status.platform, "linux");
  assert.equal(status.input.available, false);
  await tools.startControl({ reason: "write a note" });
  assert.match(dialogs[0].detail, /can't send clicks or keystrokes/);
  const task = await tools.startControlTask({ request: "Write hello", plan: ["set text", "verify"] });
  let seen = await tools.observeScreen({ taskId: task.id });
  assert.equal(seen.elements.find((element) => element.path === "1.2").secure, true);
  const set = await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "1.0", text: "hello" });
  assert.equal(set.status, "action-confirmed");
  assert.equal(state.field, "hello");
  assert.deepEqual(calls.find((call) => call.args.at(-1) === "set-value").stdin.expect, { role: "text", label: "Body" });
  seen = await tools.observeScreen({ taskId: task.id });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "1.2", text: "hunter2" }), { code: "SECURE_FIELD" });
  // The rule in control.mjs stops it before the helper is asked.
  assert.ok(!calls.some((call) => call.args.at(-1) === "set-value" && call.stdin.path === "1.2"));
  // And the helper's own refusal reaches HANNAH if it ever is asked.
  await assert.rejects(adapter.act("set-value", { path: "1.2", value: "x" }), { code: "SECURE_FIELD" });
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "1.1" });
  assert.equal(state.pressed, 1);
});

test("on Wayland, clicks, scrolling, typing and keys are refused with the reason, before any dialog or helper call", async () => {
  const { calls, adapter } = linuxDesktop();
  assert.equal(adapter.sessionType, "wayland");
  assert.match(adapter.inputUnavailable, /RemoteDesktop portal/);
  const { tools, dialogs } = setup({ platformAdapter: adapter });
  await tools.startControl({ reason: "type" });
  const task = await tools.startControlTask({ request: "Type", plan: ["type"] });
  const seen = await tools.observeScreen({ taskId: task.id });
  const before = { dialogs: dialogs.length, calls: calls.length };
  for (const options of [{ action: "type", text: "hi" }, { action: "key", key: "return" }, { action: "click", x: 5, y: 5 }, { action: "scroll", dy: 3 }, { action: "drag", fromX: 1, fromY: 1, toX: 2, toY: 2 }]) {
    await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, ...options }), { code: "INPUT_UNAVAILABLE", message: /Wayland/ });
  }
  assert.equal(dialogs.length, before.dialogs, "nobody was asked about something that can't happen");
  assert.equal(calls.length, before.calls, "the helper wasn't started");
  await assert.rejects(adapter.act("click", { x: 1, y: 1 }), { code: "INPUT_UNAVAILABLE" });
  // X11 sessions are refused too (input isn't built there), with their own reason.
  const x11 = linuxDesktop({ env: { XDG_SESSION_TYPE: "x11", DISPLAY: ":0" } }).adapter;
  assert.equal(x11.sessionType, "x11");
  await assert.rejects(x11.act("type", { text: "hi" }), { code: "INPUT_UNAVAILABLE", message: /aren't built for Linux/ });
  assert.equal(linuxSessionType({ WAYLAND_DISPLAY: "wayland-0" }), "wayland");
  assert.equal(linuxSessionType({ DISPLAY: ":1" }), "x11");
});

test("on Linux without the AT-SPI libraries, starting control says what's missing", async () => {
  const { adapter } = linuxDesktop({ accessibility: false });
  const { tools } = setup({ platformAdapter: adapter });
  await assert.rejects(tools.startControl({ reason: "x" }), { code: "ACCESSIBILITY_UNAVAILABLE", message: /gir1\.2-atspi-2\.0/ });
  assert.match((await tools.controlStatus()).reason, /python3-gi/);
});

// A static check only: electron-builder --linux --dir has not been run on this branch (the Electron
// project under client/electron is generated, and the Linux build was never made here), so a packaged
// resources/linux-control/hannah_atspi_control.py is UNVERIFIED until a Linux packaging run shows it.
test("the Linux helper's packaging and development paths point at the helper in the source tree", () => {
  const yml = readFileSync(path.join(clientRoot, "electron-builder.yml"), "utf8");
  const linux = yml.slice(yml.indexOf("\nlinux:"));
  const from = linux.match(/- from: (\S+linux-control\S*)/)?.[1];
  const to = linux.match(/to: (linux-control\/\S+)/)?.[1];
  assert.ok(from && to, "electron-builder.yml ships the helper with linux.extraResources");
  // prepare-electron-release.mjs copies the yml into client/electron, so its paths resolve from there.
  const prepare = readFileSync(path.join(clientRoot, "scripts", "prepare-electron-release.mjs"), "utf8");
  assert.match(prepare, /writeFileSync\(resolve\(electronRoot, "electron-builder\.yml"\)/);
  assert.ok(existsSync(path.resolve(clientRoot, "electron", from)), `${from} exists, resolved from client/electron`);
  // plugin.mjs looks for it at resources/<to> when packaged and at <appPath>/../native/linux-control in development.
  const plugin = readFileSync(path.join(here, "electron", "dist", "plugin.mjs"), "utf8");
  assert.equal(to, "linux-control/hannah_atspi_control.py");
  assert.match(plugin, /process\.resourcesPath, "linux-control", "hannah_atspi_control\.py"/);
  assert.match(plugin, /app\.getAppPath\(\), "\.\.", "native", "linux-control", "hannah_atspi_control\.py"/);
  assert.ok(existsSync(path.resolve(clientRoot, "electron", "..", "native", "linux-control", "hannah_atspi_control.py")));
});

// ----- Windows: the UI Automation helper through a fake execFile (no PowerShell, no desktop) -----

const WINDOWS_HELPER = path.join(clientRoot, "native", "windows-control", "hannah_uia_control.ps1");

test("the Windows adapter runs the helper with Windows PowerShell by full path, without profiles, one command per process", async () => {
  const { execFile, calls } = fakeExec((command) => (command === "status" ? { ok: true, platform: "win32", accessibility: true, input: true } : { ok: true, typed: 1 }));
  let clock = 0;
  const adapter = createWindowsAdapter({ helperPath: "C:\\Program Files\\HANNAH\\resources\\windows-control\\hannah_uia_control.ps1", execFile, env: { SystemRoot: "D:\\Windows" }, now: () => clock });
  assert.equal(adapter.platform, "win32");
  assert.equal(adapter.inputUnavailable, undefined, "clicks and keys are available on Windows");
  assert.equal((await adapter.status()).accessibility, true);
  // Not "powershell" from PATH, which anything could shadow.
  assert.equal(calls[0].file, "D:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe");
  assert.deepEqual(calls[0].args, ["-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", "C:\\Program Files\\HANNAH\\resources\\windows-control\\hannah_uia_control.ps1", "status"]);
  assert.equal(calls[0].options.timeout, 20_000);
  assert.equal(calls[0].options.windowsHide, true);
  assert.equal(windowsPowerShellPath({}), "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe");
  // Text outside ASCII reaches PowerShell as \u escapes, whatever the console's code page.
  await adapter.act("type", { text: "café “quotes” 😀" });
  assert.match(calls[1].raw, /^[\x20-\x7e]*$/);
  assert.equal(calls[1].stdin.text, "café “quotes” 😀");
  assert.equal(calls[1].args.at(-1), "type");
  assert.equal(JSON.parse(asciiJson({ text: "naïve\n" })).text, "naïve\n");
  // Starting PowerShell takes a while: a status answer is reused for a few seconds.
  await adapter.status();
  assert.equal(calls.length, 2);
  clock += 6_000;
  await adapter.status();
  assert.equal(calls.length, 3);
});

test("the Windows adapter turns helper errors, a missing PowerShell and timeouts into clear errors", async () => {
  const errorExec = fakeExec(() => ({ ok: false, code: "CHANGED", error: "The interface changed." }));
  await assert.rejects(createWindowsAdapter({ helperPath: "C:\\h.ps1", execFile: errorExec.execFile }).act("press", { path: "0.2" }), { code: "CHANGED", message: "The interface changed." });
  const missing = fakeExec(() => ({ processError: Object.assign(new Error("spawn powershell.exe ENOENT"), { code: "ENOENT" }) }));
  await assert.rejects(createWindowsAdapter({ helperPath: "C:\\h.ps1", execFile: missing.execFile }).status(), { code: "UNAVAILABLE", message: /Windows PowerShell/ });
  const slow = fakeExec(() => ({ processError: Object.assign(new Error("killed"), { killed: true, signal: "SIGTERM" }) }));
  await assert.rejects(createWindowsAdapter({ helperPath: "C:\\h.ps1", execFile: slow.execFile, timeoutMs: 50 }).observe({}), { code: "TIMEOUT" });
  // A warning PowerShell printed before the answer doesn't hide it: the last line is the answer.
  const chatty = fakeExec(() => ({ processError: null, stdout: "WARNING: something\r\n{\"ok\":true,\"apps\":[]}\r\n" }));
  assert.deepEqual((await createWindowsAdapter({ helperPath: "C:\\h.ps1", execFile: chatty.execFile }).running()).apps, []);
  // A failed status isn't reused.
  let fails = true;
  const flaky = fakeExec(() => (fails ? { processError: Object.assign(new Error("exit 1"), { code: 1 }), stdout: "" } : { ok: true, accessibility: true }));
  const adapter = createWindowsAdapter({ helperPath: "C:\\h.ps1", execFile: flaky.execFile });
  await assert.rejects(adapter.status(), { code: "FAILED" });
  fails = false;
  assert.equal((await adapter.status()).accessibility, true);
});

/** A Windows desktop behind the fake helper: the app in front with a text field, a button and a password field. */
function windowsDesktop({ accessibility = true, reason } = {}) {
  const state = {
    app: { name: "Notepad", bundleId: "notepad", pid: 4242, active: true },
    title: "notes.txt - Notepad",
    field: "",
    pressed: [],
  };
  const observation = () => ({
    ok: true,
    app: state.app,
    window: { index: 0, title: state.title, frame: { x: 0, y: 0, width: 1000, height: 700 } },
    windows: [{ index: 0, title: state.title, minimized: false }],
    focused: { role: "Edit", label: "Text Editor" },
    dialogs: [], errors: [], text: "",
    elements: [
      { path: "0.0", role: "Edit", label: "Text Editor", value: state.field, focused: true, actions: ["Value"], frame: { x: 10, y: 60, width: 980, height: 600 } },
      { path: "0.1", role: "Button", label: "Apply", actions: ["Invoke"], frame: { x: 10, y: 10, width: 60, height: 24 } },
      { path: "0.2", role: "Edit", label: "Password", secure: true, frame: { x: 100, y: 10, width: 120, height: 24 } },
    ],
    fingerprint: `${state.title}|${state.field}|${state.pressed.length}`,
  });
  const { execFile, calls } = fakeExec((command, options) => {
    if (command === "status") return accessibility ? { ok: true, platform: "win32", accessibility: true, input: true, frontmost: state.app } : { ok: true, platform: "win32", accessibility: false, reason };
    if (command === "observe" || command === "frontmost") return observation();
    if (command === "running") return { ok: true, apps: [state.app] };
    if (command === "set-value") { state.field = options.value; return { ok: true, value: options.value }; }
    if (command === "type") { state.field += options.text; return { ok: true, typed: options.text.length }; }
    if (command === "press") { state.pressed.push(options.path); return { ok: true, action: "Invoke" }; }
    return { ok: true };
  });
  return { state, calls, adapter: createWindowsAdapter({ helperPath: "C:\\h.ps1", execFile, env: { SystemRoot: "C:\\Windows" } }) };
}

test("on Windows, element actions, clicks, typing and keys go through the helper with the usual rules", async () => {
  const { state, calls, adapter } = windowsDesktop();
  const { tools, dialogs } = setup({ platformAdapter: adapter });
  const status = await tools.controlStatus();
  assert.equal(status.platform, "win32");
  assert.equal(status.input, undefined, "nothing says input is unavailable");
  await tools.startControl({ reason: "write a note" });
  assert.match(dialogs[0].detail, /press buttons, type, use keys, scroll, click/);
  const task = await tools.startControlTask({ request: "Write hello in Notepad", plan: ["set text", "type", "save"] });
  let seen = await tools.observeScreen({ taskId: task.id });
  assert.equal(seen.app.name, "Notepad");
  const set = await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "0.0", text: "hello" });
  assert.equal(set.status, "action-confirmed");
  assert.deepEqual(calls.find((call) => call.args.at(-1) === "set-value").stdin, { pid: 4242, path: "0.0", expect: { role: "Edit", label: "Text Editor" }, value: "hello", expectWindow: "notes.txt - Notepad" });
  const typed = await tools.controlAct({ taskId: task.id, observationId: set.observationId, action: "type", text: " world" });
  assert.equal(typed.status, "action-confirmed");
  assert.equal(state.field, "hello world");
  const saved = await tools.controlAct({ taskId: task.id, observationId: typed.observationId, action: "key", key: "s", modifiers: ["ctrl"] });
  assert.deepEqual(calls.at(-2).stdin, { pid: 4242, key: "s", modifiers: ["ctrl"], expectWindow: "notes.txt - Notepad" }, "the key went to the helper (then HANNAH looked again)");
  const clicked = await tools.controlAct({ taskId: task.id, observationId: saved.observationId, action: "double-click", x: 500, y: 300 });
  assert.deepEqual(calls.at(-2).stdin, { pid: 4242, x: 500, y: 300, button: "left", count: 2, expectWindow: "notes.txt - Notepad" });
  assert.equal(calls.at(-2).args.at(-1), "click");
  // Password fields: refused here before the helper is asked, by element and by point.
  seen = await tools.observeScreen({ taskId: task.id });
  const before = calls.length;
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "0.2", text: "hunter2" }), { code: "SECURE_FIELD" });
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "click", x: 150, y: 20 }), { code: "SECURE_FIELD" });
  // Win+L locks the computer: refused. Win+R opens Run: asked.
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: clicked.observationId, action: "key", key: "l", modifiers: ["win"] }), { code: "STALE" }, "only the latest observation");
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "key", key: "l", modifiers: ["win"] }), { code: "REFUSED", message: /locks/ });
  assert.equal(calls.length, before, "the helper wasn't asked");
  const asked = dialogs.length;
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "key", key: "r", modifiers: ["windows"] });
  assert.equal(dialogs.length, asked + 1);
  assert.match(dialogs.at(-1).detail, /Run, which runs commands/);
});

test("on Windows, actions go through the same policy as macOS and Linux: autopilot covers only its apps; Run, Task Manager and deleting keys ask on autopilot; Win+L is refused", async () => {
  const { adapter, calls } = windowsDesktop();
  const dialogs = [];
  const store = { folders: [], allowedCommands: [] };
  const policy = createPolicy({ load: async () => store, save: async () => undefined, record: async () => undefined, confirm: async (dialog) => { dialogs.push(dialog); return 0; } });
  const tools = createControlTools({ adapter, confirm: async (dialog) => { dialogs.push(dialog); return 0; }, policy, record: async (entry) => policy.note(entry), ownPid: 999, neverPress: NEVER_PRESS, askBeforePress: ASK_BEFORE_PRESS, sleep: async () => {} });

  // Autopilot for another app: typing in Notepad still asks.
  await policy.startAutopilot({ task: "Write a note", apps: ["Word"] });
  await tools.startControl({ reason: "write a note" });
  const task = await tools.startControlTask({ request: "Write hello in Notepad", plan: ["type"] });
  let seen = await tools.observeScreen({ taskId: task.id });
  let before = dialogs.length;
  seen = await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "set-value", path: "0.0", text: "hi" });
  assert.equal(dialogs.length, before + 1);
  await tools.stopControl({});
  await policy.stopAutopilot({ reason: "finished" });

  // Autopilot that names Notepad: ordinary actions run without asking.
  await policy.startAutopilot({ task: "Write a note", apps: ["Notepad"] });
  await tools.startControl({ reason: "write a note" });
  const second = await tools.startControlTask({ request: "Write hello in Notepad", plan: ["type", "save"] });
  seen = await tools.observeScreen({ taskId: second.id });
  before = dialogs.length;
  seen = await tools.controlAct({ taskId: second.id, observationId: seen.observationId, action: "type", text: " world" });
  seen = await tools.controlAct({ taskId: second.id, observationId: seen.observationId, action: "key", key: "s", modifiers: ["ctrl"] });
  assert.equal(dialogs.length, before, "inside autopilot's scope nothing asks");
  // Shortcuts into Run or Task Manager, and deleting, are high: they ask on autopilot, saying why.
  for (const [key, modifiers, why] of [["r", ["win"], /Run, which runs commands/], ["escape", ["ctrl", "shift"], /Task Manager/], ["backspace", ["ctrl"], /deletes/]]) {
    seen = await tools.controlAct({ taskId: second.id, observationId: seen.observationId, action: "key", key, modifiers });
    assert.match(dialogs.at(-1).detail, why);
    assert.match(dialogs.at(-1).detail, /Autopilot is on for “Write a note”, but this asks because/);
  }
  assert.equal(dialogs.length, before + 3);
  // Win+L is refused before the policy or the helper sees it, autopilot or not.
  const helperCalls = calls.length;
  await assert.rejects(tools.controlAct({ taskId: second.id, observationId: seen.observationId, action: "key", key: "l", modifiers: ["win"] }), { code: "REFUSED", message: /locks/ });
  assert.equal(calls.length, helperCalls);
  assert.equal(dialogs.length, before + 3);
  await tools.stopControl({});
  await policy.stopAutopilot({ reason: "stopped" });
});

test("Windows security prompts, Credential Manager and the lock screen are never controlled; Registry Editor, Task Manager, consoles and Control Panel ask every time", async () => {
  const refused = (app) => NEVER_CONTROL.some((rule) => rule.test(app));
  for (const bundleId of ["consent", "CredentialUIBroker", "LogonUI", "LockApp", "SecHealthUI", "PinEnrollmentBroker"]) assert.ok(refused({ name: "x", bundleId }), bundleId);
  assert.ok(refused({ name: "Windows Security", bundleId: "SecHealthUI" }));
  assert.ok(refused({ name: "KeePass Password Safe", bundleId: "KeePass" }), "password managers, as everywhere");
  assert.ok(!refused({ name: "Notepad", bundleId: "notepad" }));
  assert.ok(!refused({ name: "Windows Explorer", bundleId: "explorer" }), "File Explorer itself is fine");
  for (const title of ["Credential Manager", "Stored User Names and Passwords", "User Account Control", "Windows Security"]) assert.match(title, NEVER_CONTROL_WINDOW);
  assert.doesNotMatch("Credential Manager - how to use it - Microsoft Edge", NEVER_CONTROL_WINDOW);
  for (const name of ["regedit", "Taskmgr", "cmd", "conhost", "WindowsTerminal", "powershell", "pwsh", "mmc", "SystemSettings", "control", "wsl"]) assert.match(name, ASK_EVERY_PROCESS, name);
  assert.doesNotMatch("notepad", ASK_EVERY_PROCESS);
  for (const name of ["Registry Editor", "Task Manager", "Windows Command Processor", "Console Window Host", "Windows PowerShell", "Microsoft Management Console", "Settings"]) assert.match(name, ASK_EVERY_ACTION, name);
  assert.doesNotMatch("Notepad", ASK_EVERY_ACTION);
  for (const title of ["Control Panel", "All Control Panel Items", "Programs and Features", "System Properties", "Settings"]) assert.match(title, ASK_EVERY_WINDOW, title);
  assert.doesNotMatch("notes.txt - Notepad", ASK_EVERY_WINDOW);

  const { state, adapter } = windowsDesktop();
  const { tools, dialogs } = setup({ platformAdapter: adapter });
  await tools.startControl({ reason: "help" });
  const task = await tools.startControlTask({ request: "Change a setting", plan: ["press"] });
  // Credential Manager is a page in File Explorer: refused by its title.
  state.app = { name: "Windows Explorer", bundleId: "explorer", pid: 300 };
  state.title = "Credential Manager";
  await assert.rejects(tools.observeScreen({ taskId: task.id }), { code: "REFUSED_APP", message: /Credential Manager/ });
  await assert.rejects(tools.controlWindow({ app: "Windows Explorer", action: "minimize" }), { code: "REFUSED_APP" });
  state.app = { name: "consent", bundleId: "consent", pid: 301 };
  state.title = "User Account Control";
  await assert.rejects(tools.observeScreen({ taskId: task.id }), { code: "REFUSED_APP" });
  // Registry Editor in German: the process name still says what it is, so every action asks.
  state.app = { name: "Registrierungs-Editor", bundleId: "regedit", pid: 302 };
  state.title = "Registrierungs-Editor";
  let seen = await tools.observeScreen({ taskId: task.id });
  let asked = dialogs.length;
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "press", path: "0.1" });
  assert.equal(dialogs.length, asked + 1);
  assert.match(dialogs.at(-1).detail, /can run commands or change system settings/);
  // A Control Panel page in File Explorer: asked by its title, and declining means nothing is pressed.
  state.app = { name: "Windows Explorer", bundleId: "explorer", pid: 300 };
  state.title = "Control Panel";
  const { tools: declining, dialogs: declined } = setup({ platformAdapter: adapter, answers: [0, 1] });
  await declining.startControl({ reason: "help" });
  const other = await declining.startControlTask({ request: "x", plan: ["press"] });
  seen = await declining.observeScreen({ taskId: other.id });
  const pressedBefore = state.pressed.length;
  await assert.rejects(declining.controlAct({ taskId: other.id, observationId: seen.observationId, action: "press", path: "0.1" }), { code: "DENIED" });
  assert.equal(state.pressed.length, pressedBefore);
  assert.equal(declined.length, 2);
  assert.match(declined[1].detail, /can run commands or change system settings/);
});

test("on Windows, a lock key is refused even where every action asks; the Start menu, Run and shutting down ask; File Explorer isn't quit", async () => {
  for (const name of ["SearchHost", "SearchApp", "StartMenuExperienceHost", "ShellExperienceHost"]) assert.match(name, ASK_EVERY_PROCESS, name);
  for (const title of ["Run", "Shut Down Windows"]) assert.match(title, ASK_EVERY_WINDOW, title);
  assert.doesNotMatch("Running notes.txt - Notepad", ASK_EVERY_WINDOW);
  const { state, calls, adapter } = windowsDesktop();
  const { tools, dialogs } = setup({ platformAdapter: adapter });
  await tools.startControl({ reason: "help" });
  const task = await tools.startControlTask({ request: "x", plan: ["key"] });
  state.app = { name: "Windows PowerShell", bundleId: "powershell", pid: 310 };
  state.title = "Windows PowerShell";
  let seen = await tools.observeScreen({ taskId: task.id });
  const asked = dialogs.length;
  await assert.rejects(tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "key", key: "l", modifiers: ["win"] }), { code: "REFUSED", message: /locks/ });
  assert.equal(dialogs.length, asked, "refused outright, not offered as a question");
  // The Start menu's search starts whatever is typed into it: every action asks.
  state.app = { name: "Search", bundleId: "SearchHost", pid: 311 };
  state.title = "Search";
  seen = await tools.observeScreen({ taskId: task.id });
  await tools.controlAct({ taskId: task.id, observationId: seen.observationId, action: "type", text: "regedit" });
  assert.equal(dialogs.length, asked + 1);
  assert.match(dialogs.at(-1).detail, /can run commands or change system settings/);
  // File Explorer is the desktop and taskbar too: refused before any question, and the helper isn't asked to quit.
  state.app = { name: "Windows Explorer", bundleId: "explorer", pid: 300 };
  await assert.rejects(tools.quitApp({ app: "explorer", taskId: task.id }), { code: "REFUSED", message: /desktop and taskbar/ });
  assert.equal(dialogs.length, asked + 1);
  assert.ok(!calls.some((call) => call.args.at(-1) === "quit"));
});

test("Windows keys that lock or open system tools are refused or asked", () => {
  assert.equal(riskyKey("l", ["win"]).refuse, true);
  assert.equal(riskyKey("L", ["Windows"]).refuse, true);
  assert.equal(riskyKey("delete", ["ctrl", "alt"]).refuse, true);
  assert.deepEqual(riskyKey("escape", ["ctrl", "shift"]), { ask: true, why: "opens Task Manager" });
  assert.equal(riskyKey("r", ["win"]).ask, true);
  assert.equal(riskyKey("x", ["super"]).ask, true);
  assert.equal(riskyKey("i", ["win"]).ask, true);
  assert.equal(riskyKey("f4", ["alt"]).ask, true);
  assert.equal(riskyKey("w", ["ctrl"]).ask, true);
  assert.equal(riskyKey("s", ["ctrl"]), null);
  assert.equal(riskyKey("e", ["win"]), null, "File Explorer is harmless");
});

test("on Windows without UI Automation (Constrained Language Mode), starting control says why", async () => {
  const { adapter } = windowsDesktop({ accessibility: false, reason: "PowerShell on this computer runs in Constrained Language Mode (set by your organization)." });
  const { tools } = setup({ platformAdapter: adapter });
  await assert.rejects(tools.startControl({ reason: "x" }), { code: "ACCESSIBILITY_UNAVAILABLE", message: /Constrained Language Mode/ });
});

// A static check of the packaging. CI's windows-latest Electron job checks the packaged file and runs it against Notepad.
test("the Windows helper's packaging and development paths point at the helper in the source tree", () => {
  const yml = readFileSync(path.join(clientRoot, "electron-builder.yml"), "utf8");
  const win = yml.slice(yml.indexOf("\nwin:"), yml.indexOf("\nnsis:"));
  const from = win.match(/- from: (\S+windows-control\S*)/)?.[1];
  const to = win.match(/to: (windows-control\/\S+)/)?.[1];
  assert.ok(from && to, "electron-builder.yml ships the helper with win.extraResources");
  assert.ok(existsSync(path.resolve(clientRoot, "electron", from)), `${from} exists, resolved from client/electron`);
  assert.equal(to, "windows-control/hannah_uia_control.ps1");
  const plugin = readFileSync(path.join(here, "electron", "dist", "plugin.mjs"), "utf8");
  assert.match(plugin, /process\.resourcesPath, "windows-control", "hannah_uia_control\.ps1"/);
  assert.match(plugin, /app\.getAppPath\(\), "\.\.", "native", "windows-control", "hannah_uia_control\.ps1"/);
  assert.match(plugin, /process\.platform === "win32" \? windowsControlHelper\(\)/);
  const workflow = readFileSync(path.join(clientRoot, "..", ".github", "workflows", "build.yml"), "utf8");
  assert.match(workflow, /win-unpacked\/resources\/windows-control\/hannah_uia_control\.ps1/);
  assert.match(workflow, /scripts\/windows-control-check\.mjs/);
});

// The helper can't run on macOS or on the Linux CI job, so these guard what would break it on Windows.
test("the Windows helper answers every command HANNAH sends, in a form Windows PowerShell 5.1 can run", () => {
  const source = readFileSync(WINDOWS_HELPER, "utf8");
  // Without a byte order mark, Windows PowerShell reads scripts in the ANSI code page: ASCII only.
  assert.match(source, /^[\x09\x0a\x0d\x20-\x7e]*$/, "the helper is plain ASCII");
  const commands = ["status", "request-access", "running", "observe", "frontmost", "activate", "quit", "window", ...CONTROL_ACTIONS.filter((action) => !["double-click", "right-click"].includes(action))];
  for (const command of commands) assert.match(source, new RegExp(`case "${command}":`), `the helper handles ${command}`);
  // The .NET Framework's compiler is C# 5: no interpolated strings, null-conditional operators, nameof or out var.
  const csharp = source.slice(source.indexOf("$source = @'"), source.indexOf("\n'@"));
  assert.ok(csharp.length > 1000);
  const code = csharp.split("\n").filter((line) => !/^\s*(\/\/|\/\*\*|\*)/.test(line)).join("\n").replace(/"(?:[^"\\\n]|\\.)*"/g, '""');
  assert.doesNotMatch(code, /\$"/);
  assert.doesNotMatch(code, /\?\.[A-Za-z]/);
  assert.doesNotMatch(code, /\bnameof\(/);
  assert.doesNotMatch(code, /\bout var\b/);
  // A compiler warning would otherwise fail Add-Type.
  assert.match(source, /-IgnoreWarnings/);
  // Starting the helper takes a second or two after the app checked what's in front: every input
  // command checks the app and window again right before sending, and element paths check the window.
  for (const name of ["Click", "Drag", "Scroll", "TypeText", "Key"]) {
    const body = csharp.slice(csharp.indexOf(`static Dictionary<string, object> ${name}() {`));
    assert.match(body.slice(0, body.indexOf("Send(")), /RequireForeground\(\);/, `${name} checks the window in front before sending input`);
  }
  assert.match(csharp, /windows\[indexes\[0\]\]\.Element;\s*CheckWindowTitle\(element\);/);
  // Quitting File Explorer would ask to shut Windows down.
  assert.match(csharp.slice(csharp.indexOf("Quit() {")), /^[\s\S]{0,400}"explorer"[\s\S]{0,80}throw Fail\("REFUSED"/);
  // The helper refuses password fields itself too, and never kills an app (quit asks it to close).
  assert.ok((source.match(/"SECURE_FIELD"/g) || []).length >= 3);
  assert.doesNotMatch(source, /\.Kill\(/);
});

// Static checks again (no PowerShell here): the helper compiles its C# once and keeps the DLL, and
// anything wrong with the kept copy falls back to compiling in memory instead of failing.
test("the Windows helper keeps its compiled C# between requests, with the in-memory compile as the fallback", () => {
  const source = readFileSync(WINDOWS_HELPER, "utf8");
  const script = source.slice(source.indexOf("\n'@") + 4);
  const importer = script.slice(script.indexOf("function Import-HelperAssembly"), script.indexOf("\ntry {"));
  assert.ok(importer.length > 500, "Import-HelperAssembly is defined before it is used");
  // Kept in the user's own app-data folder, named by a hash of exactly what was compiled.
  assert.match(script, /\$env:LOCALAPPDATA/);
  assert.match(script, /'HANNAH\\uia-helper'/);
  assert.match(importer, /SHA256\]::Create\(\)/);
  assert.match(importer, /\$key = \$Source \+ .*\[Environment\]::Version.*\$References -join/);
  // Loaded when present; otherwise compiled to a private folder, moved into place, then loaded.
  assert.match(importer, /if \(Test-Path -LiteralPath \$dll\) \{\s*\$kept = \$true\s*Add-Type -Path \$dll/);
  assert.match(importer, /CompileAssemblyFromSource\(\$options, \$Source\)/);
  assert.match(importer, /\[System\.IO\.File\]::Move\(\$temp, \$dll\)/);
  assert.match(importer, /-not \$_\.IsWarning/, "warnings don't fail the build, as with -IgnoreWarnings");
  // The fallback: the same in-memory Add-Type as before, whenever the type didn't load from the cache.
  assert.match(importer, /if \(-not \('HannahUiaHelper' -as \[type\]\)\) \{[\s\S]*Add-Type -TypeDefinition \$Source -ReferencedAssemblies \$References -IgnoreWarnings/);
  // Only files in that folder are removed: a kept DLL that failed to load, older builds and the build folder.
  for (const removal of importer.match(/Remove-Item[^\n]*/g)) assert.match(removal, /-LiteralPath \$(dll|work|old\.FullName)\b/, removal);
  // Called inside the try that turns failures into "UI Automation couldn't be loaded".
  assert.match(script, /\ntry \{[\s\S]*Import-HelperAssembly \$source \$references\n\} catch \{\n  \$reason = "Windows UI Automation couldn't be loaded/);
  // status reports how the helper was loaded; the answer is still one JSON object.
  assert.match(script, /if \(\$Command -eq 'status' -and \$answer\.StartsWith\('\{"ok":true,'\)\) \{ \$answer = '\{"ok":true,"helperCache":"' \+ \$script:HelperCache \+ '",' \+ \$answer\.Substring\(11\) \}/);
  assert.equal('{"ok":true,'.length, 11);
});
