// HANNAH Pilot's main-process host (electron/dist/pilot-host.mjs): pixel mapping, Esc twice,
// takeover, push to talk, the confirmation pill, and the windows it opens (with a fake Electron).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
  clampCountdown, countInputSources, createConfirmation, createEscDetector, createPilotHost, createPushToTalk, createTakeoverDetector,
  defaultPushToTalk, dipToFrame, frameToDip, parsePillTitle, PILOT_EVENTS, PILOT_HOST_METHODS, validAccelerator,
} from "./electron/dist/pilot-host.mjs";
import { OVERLAY_HTML, PILL_HTML, pageUrl } from "./electron/dist/pilot-overlay-page.mjs";

const here = path.dirname(fileURLToPath(import.meta.url));

function clock(start = 1_000) {
  let at = start;
  return { now: () => at, advance: (ms) => { at += ms; } };
}

test("maps screenshot pixels to screen DIP on a scaled second display, and back", () => {
  // A 2880×1800 Retina display at 1440×900 points, right of a 1920-wide primary; the frame was cut to 1280×800.
  const bounds = { x: 1920, y: 0, width: 1440, height: 900 };
  const frame = { width: 1280, height: 800 };
  assert.deepEqual(frameToDip({ x: 0, y: 0 }, frame, bounds), { x: 1920, y: 0 });
  assert.deepEqual(frameToDip({ x: 640, y: 400 }, frame, bounds), { x: 1920 + 720, y: 450 });
  assert.deepEqual(frameToDip({ x: 1280, y: 800 }, frame, bounds), { x: 3360, y: 900 });
  assert.deepEqual(dipToFrame({ x: 2640, y: 450 }, frame, bounds), { x: 640, y: 400 });
  // On the other display: not in this frame.
  assert.equal(dipToFrame({ x: 100, y: 100 }, frame, bounds), null);
  // A display above and left of the primary (negative origin).
  assert.deepEqual(frameToDip({ x: 100, y: 50 }, { width: 1000, height: 500 }, { x: -2000, y: -1000, width: 2000, height: 1000 }), { x: -1800, y: -900 });
});

test("Esc twice within one second stops; slower presses don't", () => {
  const time = clock();
  const esc = createEscDetector({ now: time.now });
  assert.equal(esc.press(), false);
  time.advance(1200);
  assert.equal(esc.press(), false, "more than a second apart");
  time.advance(900);
  assert.equal(esc.press(), true, "within a second");
  time.advance(100);
  assert.equal(esc.press(), false, "a third press starts over");
  time.advance(1000);
  assert.equal(esc.press(), true, "exactly one second still counts");
});

test("takeover: the person's move counts, Pilot's announced move and drift don't", () => {
  const time = clock();
  const takeover = createTakeoverDetector({ now: time.now, tolerance: 4, graceMs: 1200 });
  assert.equal(takeover.sample({ x: 100, y: 100 }), false, "first sample is the baseline");
  assert.equal(takeover.sample({ x: 102, y: 101 }), false, "drift within tolerance");
  assert.equal(takeover.sample({ x: 160, y: 130 }), true, "an unannounced move");
  assert.equal(takeover.sample({ x: 160, y: 130 }), false, "still");
  // Pilot moves the pointer to (500, 400).
  takeover.expect({ x: 500, y: 400 });
  time.advance(50);
  assert.equal(takeover.sample({ x: 300, y: 260 }), false, "on the way");
  time.advance(50);
  assert.equal(takeover.sample({ x: 500, y: 400 }), false, "arrived");
  time.advance(150);
  assert.equal(takeover.sample({ x: 501, y: 400 }), false, "settled: the grace ended early");
  time.advance(50);
  assert.equal(takeover.sample({ x: 520, y: 380 }), true, "after arriving, the person's move counts again");
  // A grace that runs out without arriving.
  takeover.expect({ x: 900, y: 900 });
  time.advance(1300);
  assert.equal(takeover.sample({ x: 520, y: 380 }), false);
  assert.equal(takeover.sample({ x: 700, y: 380 }), true);
  assert.equal(takeover.sample({ x: Number.NaN, y: 0 }), false, "a bad sample is ignored");
});

test("push to talk: press to talk, press again to send; a held, repeating shortcut sends on release", () => {
  const time = clock();
  const talk = createPushToTalk({ now: time.now, repeatMs: 1100, releaseGapMs: 450, maxMs: 60_000 });
  assert.equal(talk.press(), "down");
  time.advance(3000);
  assert.equal(talk.tick(), null, "no repeats: still talking");
  assert.equal(talk.press(), "up", "second press sends");
  // Held: the system repeats the shortcut, then the repeats stop.
  time.advance(2000);
  assert.equal(talk.press(), "down");
  time.advance(500);
  assert.equal(talk.press(), null, "first repeat");
  time.advance(33);
  assert.equal(talk.press(), null, "repeat");
  time.advance(300);
  assert.equal(talk.tick(), null, "repeats may pause briefly");
  time.advance(200);
  assert.equal(talk.tick(), "up", "repeats stopped: let go");
  assert.equal(talk.active, false);
  // Talking too long ends by itself.
  time.advance(5000);
  assert.equal(talk.press(), "down");
  time.advance(60_000);
  assert.equal(talk.tick(), "up");
  assert.equal(talk.cancel(), null);
});

test("confirmation: Now goes ahead, Cancel and the countdown don't, and it settles once", async () => {
  const timers = [];
  const fake = { setTimer: (fn, ms) => { timers.push({ fn, ms }); return timers.length; }, clearTimer: () => {} };
  const yes = createConfirmation({ countdownMs: 5000, ...fake });
  assert.equal(yes.finish("now"), true);
  assert.equal(yes.finish("cancel"), false);
  assert.deepEqual(await yes.promise, { go: true, via: "now" });

  const timeout = createConfirmation({ countdownMs: 5000, ...fake });
  timers.at(-1).fn();
  assert.deepEqual(await timeout.promise, { go: false, via: "timeout" }, "the default on timeout is cancel");
  assert.equal(timers.at(-1).ms, 5000);

  const cancel = createConfirmation({ countdownMs: 5000, ...fake });
  cancel.finish("cancel");
  assert.deepEqual(await cancel.promise, { go: false, via: "cancel" });

  assert.equal(clampCountdown(10), 1000);
  assert.equal(clampCountdown(10 * 60_000), 120_000);
  assert.equal(clampCountdown(undefined), 10_000);
});

test("the pill answers only for its own token", () => {
  const token = "abcdefgh12345678";
  assert.equal(parsePillTitle(`pilot-pill:${token}:now`, token), "now");
  assert.equal(parsePillTitle(`pilot-pill:${token}:cancel`, token), "cancel");
  assert.equal(parsePillTitle("pilot-pill:zzzzzzzz12345678:now", token), null);
  assert.equal(parsePillTitle(`pilot-pill:${token}:maybe`, token), null);
  assert.equal(parsePillTitle("HANNAH Pilot", token), null);
});

test("talk shortcut: Control+Space, Control+Shift+Space with several input sources on a Mac", () => {
  assert.equal(defaultPushToTalk({ platform: "win32" }), "Control+Space");
  assert.equal(defaultPushToTalk({ platform: "darwin", inputSources: 1 }), "Control+Space");
  assert.equal(defaultPushToTalk({ platform: "darwin", inputSources: 2 }), "Control+Shift+Space");
  const defaults = `(\n {\n InputSourceKind = "Keyboard Layout";\n "KeyboardLayout ID" = 0;\n },\n {\n "Bundle ID" = "com.apple.inputmethod.Kotoeri";\n InputSourceKind = "Keyboard Input Method";\n },\n {\n "Input Mode" = "com.apple.inputmethod.Japanese";\n InputSourceKind = "Input Mode";\n }\n)`;
  assert.equal(countInputSources(defaults), 2);
  assert.equal(countInputSources(""), 0);
  assert.equal(validAccelerator("Control+Shift+Space"), "Control+Shift+Space");
  assert.equal(validAccelerator(" Alt + F9 "), "Alt+F9");
  assert.equal(validAccelerator("Space"), null, "needs a modifier");
  assert.equal(validAccelerator("Control+Foo"), null);
  assert.equal(validAccelerator("Control+Shift"), null);
});

test("the overlay pages carry their own strict CSP and no outside resources", () => {
  for (const html of [OVERLAY_HTML, PILL_HTML]) {
    assert.match(html, /Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'/);
    assert.doesNotMatch(html, /src="http|href="http|<link /);
  }
  assert.match(pageUrl(OVERLAY_HTML), /^data:text\/html;charset=utf-8,/);
  assert.match(OVERLAY_HTML, /window\.pilotOverlay=/);
  assert.match(PILL_HTML, /window\.pilotPill=/);
});

test("plugin.mjs bridges every Pilot method and electron-main forwards Pilot events", () => {
  const plugin = readFileSync(path.join(here, "electron", "dist", "plugin.mjs"), "utf8");
  assert.match(plugin, /\.\.\.PILOT_HOST_METHODS[,\]]/);
  assert.match(plugin, /tellPage\?\.\(event, detail\)/);
  const main = readFileSync(path.join(here, "..", "..", "electron-main.ts"), "utf8");
  assert.match(main, /\.tellPage = tellPage;/);
  assert.match(main, /pilotHost\(\)\?\.stopAll\("emergency-stop"\)/);
  // The renderer listens for the same names.
  const host = readFileSync(path.join(here, "..", "..", "src", "services", "pilot", "host.ts"), "utf8");
  for (const name of Object.values(PILOT_EVENTS)) assert.ok(host.includes(`"${name}"`), name);
});

// ----- the host with a fake Electron -----

class FakeEmitter {
  constructor() { this.handlers = {}; }
  on(event, fn) { (this.handlers[event] ??= []).push(fn); return this; }
  once(event, fn) { const wrap = (...args) => { this.handlers[event] = this.handlers[event].filter((item) => item !== wrap); fn(...args); }; return this.on(event, wrap); }
  emit(event, ...args) { for (const fn of [...(this.handlers[event] ?? [])]) fn(...args); }
}

function fakeElectron() {
  const windows = [];
  class BrowserWindow extends FakeEmitter {
    constructor(options) {
      super();
      this.options = options;
      this.bounds = { x: options.x, y: options.y, width: options.width, height: options.height };
      this.visible = false;
      this.destroyed = false;
      this.calls = [];
      this.scripts = [];
      const contents = new FakeEmitter();
      contents.executeJavaScript = async (code) => { this.scripts.push(code); };
      contents.setWindowOpenHandler = () => {};
      this.webContents = contents;
      windows.push(this);
    }
    loadURL(url) { this.url = url; queueMicrotask(() => this.webContents.emit("did-finish-load")); return Promise.resolve(); }
    setIgnoreMouseEvents(...args) { this.calls.push(["setIgnoreMouseEvents", ...args]); }
    setAlwaysOnTop(...args) { this.calls.push(["setAlwaysOnTop", ...args]); }
    setContentProtection(...args) { this.calls.push(["setContentProtection", ...args]); }
    setVisibleOnAllWorkspaces(...args) { this.calls.push(["setVisibleOnAllWorkspaces", ...args]); }
    isDestroyed() { return this.destroyed; }
    isVisible() { return this.visible; }
    showInactive() { this.visible = true; }
    hide() { this.visible = false; }
    close() { if (this.destroyed) return; this.destroyed = true; this.visible = false; this.emit("closed"); }
    getBounds() { return this.bounds; }
    setBounds(bounds) { this.bounds = bounds; }
  }
  const shortcuts = new Map();
  const taken = new Set();
  const globalShortcut = {
    register: (accelerator, fn) => { if (taken.has(accelerator)) return false; shortcuts.set(accelerator, fn); return true; },
    unregister: (accelerator) => { shortcuts.delete(accelerator); },
  };
  const displays = [
    { id: 1, bounds: { x: 0, y: 0, width: 1920, height: 1080 }, workArea: { x: 0, y: 0, width: 1920, height: 1040 }, scaleFactor: 1 },
    { id: 2, bounds: { x: 1920, y: 0, width: 1440, height: 900 }, workArea: { x: 1920, y: 25, width: 1440, height: 875 }, scaleFactor: 2 },
  ];
  let cursor = { x: 200, y: 200 };
  const screen = {
    getAllDisplays: () => displays,
    getCursorScreenPoint: () => cursor,
    getDisplayNearestPoint: (point) => displays.find((d) => point.x >= d.bounds.x && point.x < d.bounds.x + d.bounds.width) ?? displays[0],
    dipToScreenRect: (_window, rect) => ({ x: rect.x * 2, y: rect.y * 2, width: rect.width * 2, height: rect.height * 2 }),
  };
  return { BrowserWindow, globalShortcut, screen, windows, shortcuts, taken, displays, setCursor: (point) => { cursor = point; } };
}

function hostWith(electron, extra = {}) {
  const time = clock();
  const told = [];
  const intervals = [];
  const timers = [];
  const host = createPilotHost({
    ...electron, platform: "win32", now: time.now,
    tell: (event, detail) => told.push({ event, detail }),
    setInterval: (fn) => { intervals.push(fn); return intervals.length; },
    clearInterval: (id) => { intervals[id - 1] = null; },
    setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
    clearTimeout: () => {},
    captureScreen: async () => ({ image: "AAAA", mediaType: "image/jpeg", width: 1280, height: 800, windows: [], capturedAt: 1, session: {} }),
    lastCaptureDisplay: () => electron.displays[1],
    ...extra,
  });
  const poll = () => { for (const fn of intervals) fn?.(); };
  return { host, time, told, poll, timers, running: () => intervals.some(Boolean) };
}

test("the host exposes exactly the bridged methods", () => {
  const electron = fakeElectron();
  const { host } = hostWith(electron);
  for (const method of PILOT_HOST_METHODS) assert.equal(typeof host[method], "function", method);
});

test("Escape is registered only while a run is active; twice within a second stops", async () => {
  const electron = fakeElectron();
  const { host, time, told } = hostWith(electron);
  assert.equal(electron.shortcuts.has("Escape"), false, "idle: Esc belongs to other apps");
  await host.pilotRunState({ active: true, mode: "background" });
  assert.equal(electron.shortcuts.has("Escape"), true);
  electron.shortcuts.get("Escape")();
  time.advance(400);
  electron.shortcuts.get("Escape")();
  assert.deepEqual(told.filter((item) => item.event === PILOT_EVENTS.stop).map((item) => item.detail), [{ reason: "esc-twice" }]);
  await host.pilotRunState({ active: false });
  assert.equal(electron.shortcuts.has("Escape"), false, "unregistered when idle");
});

test("takeover is reported in Drive and Dry-run, not in Background, and not for Pilot's own moves", async () => {
  const electron = fakeElectron();
  const { host, time, told, poll, running } = hostWith(electron);
  const userInputs = () => told.filter((item) => item.event === PILOT_EVENTS.userInput).length;
  await host.pilotRunState({ active: true, mode: "background" });
  electron.setCursor({ x: 600, y: 600 });
  poll();
  assert.equal(userInputs(), 0, "Background: keep working, nothing stops");
  await host.pilotRunState({ active: true, mode: "drive" });
  poll();
  // Pilot clicks frame (640, 400) on display 2 → DIP (2640, 450).
  await host.pilotExpectPointer({ x: 640, y: 400, frame: { width: 1280, height: 800 }, displayId: "2" });
  electron.setCursor({ x: 2640, y: 450 });
  time.advance(50);
  poll();
  assert.equal(userInputs(), 0, "Pilot's own move");
  time.advance(200);
  electron.setCursor({ x: 2400, y: 300 });
  poll();
  assert.equal(userInputs(), 1, "the person moved");
  await host.pilotRunState({ active: false });
  poll();
  assert.equal(running(), false, "polling stops when idle");
});

test("the overlay is transparent, click-through, unfocusable, on top, protected from capture, over the captured display", async () => {
  const electron = fakeElectron();
  const { host } = hostWith(electron);
  const result = await host.pilotOverlay({ message: { kind: "target", x: 10, y: 20, state: "acting" }, frame: { width: 1280, height: 800, displayId: "2" } });
  assert.equal(result.shown, true);
  const [overlay] = electron.windows;
  assert.equal(overlay.options.transparent, true);
  assert.equal(overlay.options.frame, false);
  assert.equal(overlay.options.focusable, false);
  assert.equal(overlay.options.skipTaskbar, true);
  assert.equal(overlay.options.webPreferences.sandbox, true);
  assert.deepEqual(overlay.bounds, electron.displays[1].bounds);
  assert.deepEqual(overlay.calls.find((call) => call[0] === "setIgnoreMouseEvents"), ["setIgnoreMouseEvents", true, { forward: true }]);
  assert.deepEqual(overlay.calls.find((call) => call[0] === "setAlwaysOnTop"), ["setAlwaysOnTop", true, "screen-saver"]);
  assert.deepEqual(overlay.calls.find((call) => call[0] === "setContentProtection"), ["setContentProtection", true]);
  assert.match(overlay.url, /^data:text\/html/);
  assert.equal(overlay.visible, true);
  await new Promise((resolve) => setTimeout(resolve, 0));
  assert.equal(overlay.scripts.length, 1, "the queued message is delivered once the page has loaded");
  assert.match(overlay.scripts[0], /"kind":"target"/);
  assert.match(overlay.scripts[0], /"frame":\{"width":1280,"height":800\}/);
  await host.pilotOverlay({ message: { kind: "hide" } });
  assert.equal(overlay.visible, false);
  assert.equal(host.keepsVisibleDuringCapture(overlay), true, "Windows keeps it out of the screenshot itself");
});

test("the confirmation pill resolves Now, Cancel, Esc, and cancels on timeout", async () => {
  const electron = fakeElectron();
  const { host, timers } = hostWith(electron);
  const tokenOf = (window) => /"token":"([a-z0-9]+)"/.exec(window.scripts.join(""))?.[1];
  const settle = () => new Promise((resolve) => setTimeout(resolve, 0));

  const first = host.pilotConfirm({ summary: "Press Send in Mail", countdownMs: 5000 });
  await settle();
  const pill = electron.windows.at(-1);
  assert.equal(pill.options.focusable, true);
  assert.equal(pill.visible, true, "shown without taking focus");
  const token = tokenOf(pill);
  pill.emit("page-title-updated", { preventDefault() {} }, "pilot-pill:wrongtoken0000:now");
  pill.emit("page-title-updated", { preventDefault() {} }, `pilot-pill:${token}:now`);
  assert.deepEqual(await first, { go: true, via: "now" });
  assert.equal(pill.destroyed, true);

  const second = host.pilotConfirm({ summary: "Delete 3 files", countdownMs: 5000 });
  await settle();
  timers.at(-1).fn();
  assert.deepEqual(await second, { go: false, via: "timeout" });

  await host.pilotRunState({ active: true, mode: "drive" });
  const third = host.pilotConfirm({ summary: "Send", countdownMs: 5000 });
  await settle();
  electron.shortcuts.get("Escape")();
  assert.deepEqual(await third, { go: false, via: "cancel" }, "Esc cancels the question");

  const fourth = host.pilotConfirm({ summary: "Send", countdownMs: 5000 });
  const fifth = host.pilotConfirm({ summary: "Send again", countdownMs: 5000 });
  assert.deepEqual(await fourth, { go: false, via: "replaced" }, "a newer question cancels the older");
  host.stopAll("emergency-stop");
  assert.deepEqual(await fifth, { go: false, via: "cancel" });
});

test("push to talk: registered only when enabled, falls back when Control+Space is taken, events carry the pointer", async () => {
  const electron = fakeElectron();
  const { host, told, poll } = hostWith(electron);
  let info = await host.pilotConfigure({ enabled: false });
  assert.equal(info.pushToTalk.registered, false);
  assert.equal(electron.shortcuts.size, 0, "nothing is taken from other apps until Pilot is set up");
  electron.taken.add("Control+Space");
  info = await host.pilotConfigure({ enabled: true });
  assert.equal(info.pushToTalk.accelerator, "Control+Shift+Space");
  assert.equal(info.pushToTalk.registered, true);
  assert.match(info.pushToTalk.behavior, /press again to send/);
  electron.setCursor({ x: 2000, y: 100 });
  electron.shortcuts.get("Control+Shift+Space")();
  const down = told.find((item) => item.event === PILOT_EVENTS.pushToTalk);
  assert.deepEqual(down.detail, { phase: "down", pointer: { x: 2000, y: 100 }, displayId: "2" });
  poll();
  info = await host.pilotConfigure({ enabled: true, pushToTalk: "Alt+F9" });
  assert.equal(info.pushToTalk.accelerator, "Alt+F9");
  assert.equal(electron.shortcuts.has("Control+Shift+Space"), false, "the old shortcut is released");
  info = await host.pilotConfigure({ enabled: true, pushToTalk: "Nope" });
  assert.equal(info.pushToTalk.registered, false);
  assert.match(info.pushToTalk.error, /isn't a shortcut/);
});

test("capture goes through the consented screenshot and reports the display, in physical pixels for Windows control", async () => {
  const electron = fakeElectron();
  const reasons = [];
  const { host } = hostWith(electron, { captureScreen: async ({ reason }) => { reasons.push(reason); return { image: "AAAA", width: 1280, height: 800 }; } });
  const shot = await host.pilotCapture({ reason: "find the Send button" });
  assert.deepEqual(reasons, ["find the Send button"]);
  assert.deepEqual(shot.display, { id: "2", bounds: electron.displays[1].bounds, scaleFactor: 2, actRect: { x: 3840, y: 0, width: 2880, height: 1800 } });
});
