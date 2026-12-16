// HANNAH Pilot's desktop host, main-process side (docs/PILOT.md; the renderer half is
// src/services/pilot/host.ts). It owns what only the main process can do:
//
//  - the overlay: a transparent, click-through, always-on-top window over the display Pilot captured,
//    hidden from screen capture where the OS allows (setContentProtection), showing the companion,
//    ink, a speech bubble and the status line (pilot-overlay-page.mjs);
//  - the confirmation pill: a small window with the summary, a countdown, Cancel and Now.
//    When the countdown runs out the answer is Cancel (never "go ahead");
//  - push to talk: a global shortcut (Control+Space by default; Control+Shift+Space on a Mac with more
//    than one input source, or when Control+Space is taken). Electron reports key-down only, so:
//    press to talk, press again to send. Where the system repeats a held shortcut (Windows, most Linux
//    desktops), letting go after holding also sends. 60 seconds at most;
//  - Esc twice within one second stops everything. Escape is registered globally only while a run is
//    active, so it keeps working normally in other apps the rest of the time;
//  - your input wins (Drive and Dry-run): while a run is active the pointer is sampled every 50 ms;
//    a move Pilot didn't announce (pilotExpectPointer) counts as you taking over. Keyboard takeover
//    isn't detected: Electron has no global key hook and HANNAH adds no native dependency for one.
//
// Everything reaches the page as window events (PILOT_EVENTS) through __hannahMain.tellPage.

import { OVERLAY_HTML, PILL_HTML, pageUrl } from "./pilot-overlay-page.mjs";

export const PILOT_EVENTS = Object.freeze({
  stop: "hannah:pilot-stop",
  userInput: "hannah:pilot-user-input",
  pushToTalk: "hannah:pilot-push-to-talk",
});

export const PILOT_HOST_METHODS = Object.freeze([
  "pilotHostInfo", "pilotConfigure", "pilotRunState", "pilotOverlay", "pilotConfirm", "pilotCapture", "pilotExpectPointer",
]);

export const PILOT_LIMITS = Object.freeze({
  escDoubleMs: 1000,
  pollMs: 50,
  /** Pointer drift (DIP) that isn't a move. */
  tolerance: 4,
  /** After Pilot announces a pointer move, movement is Pilot's for this long (or until it arrives). */
  pilotMoveGraceMs: 1200,
  /** Shortcut events closer than this to the previous one are the system repeating a held key. */
  repeatMs: 1100,
  /** Repeats stopped for this long: the held shortcut was let go. */
  releaseGapMs: 450,
  talkMaxMs: 60_000,
  confirmMinMs: 1000,
  confirmMaxMs: 120_000,
  confirmDefaultMs: 10_000,
  userInputEveryMs: 500,
});

export const PUSH_TO_TALK_BEHAVIOR = "Press to talk, press again to send. Where your system repeats a held shortcut, letting go after holding it also sends. Talking stops by itself after 60 seconds.";

// ----- pure parts (exported for tests) -----

/** How many keyboard layouts and input modes macOS switches between (`defaults read com.apple.HIToolbox AppleEnabledInputSources`). */
export function countInputSources(output) {
  return (String(output || "").match(/InputSourceKind\s*=\s*"?(Keyboard Layout|Input Mode)"?/g) || []).length;
}

/** The talk shortcut to use when the person hasn't picked one. */
export function defaultPushToTalk({ platform, inputSources = 1 }) {
  // macOS switches the input source on Control+Space when there is more than one.
  if (platform === "darwin" && inputSources > 1) return "Control+Shift+Space";
  return "Control+Space";
}

/** A shortcut Electron can register: modifiers and one key, nothing else. */
export function validAccelerator(value) {
  const text = String(value ?? "").trim();
  if (!text || text.length > 60) return null;
  const parts = text.split("+").map((part) => part.trim());
  const modifiers = /^(Command|Cmd|Control|Ctrl|CommandOrControl|CmdOrCtrl|Alt|Option|AltGr|Shift|Super|Meta)$/i;
  const key = /^([A-Za-z0-9]|F([1-9]|1[0-9]|2[0-4])|Space|Tab|Backspace|Delete|Insert|Return|Enter|Up|Down|Left|Right|Home|End|PageUp|PageDown|Escape|Esc|Plus|[`\-=[\]\\;',./])$/i;
  if (parts.length < 2 || parts.some((part) => !part)) return null;
  if (!parts.slice(0, -1).every((part) => modifiers.test(part)) || !key.test(parts[parts.length - 1])) return null;
  return parts.join("+");
}

/** Screenshot pixels → screen DIP, given the frame's size and the captured display's bounds (DIP). */
export function frameToDip(point, frame, bounds) {
  const sx = bounds.width / Math.max(1, frame.width);
  const sy = bounds.height / Math.max(1, frame.height);
  return { x: Math.round(bounds.x + point.x * sx), y: Math.round(bounds.y + point.y * sy) };
}

/** Screen DIP → screenshot pixels; null outside the display. */
export function dipToFrame(point, frame, bounds) {
  if (point.x < bounds.x || point.y < bounds.y || point.x >= bounds.x + bounds.width || point.y >= bounds.y + bounds.height) return null;
  return { x: Math.round((point.x - bounds.x) * frame.width / bounds.width), y: Math.round((point.y - bounds.y) * frame.height / bounds.height) };
}

/** Esc twice within `windowMs`. press() is true on the second press. */
export function createEscDetector({ windowMs = PILOT_LIMITS.escDoubleMs, now = Date.now } = {}) {
  let last = Number.NEGATIVE_INFINITY;
  return {
    press() {
      const at = now();
      if (at - last <= windowMs) {
        last = Number.NEGATIVE_INFINITY;
        return true;
      }
      last = at;
      return false;
    },
    reset() { last = Number.NEGATIVE_INFINITY; },
  };
}

/**
 * Pointer takeover: sample() gets the cursor every poll and is true when it moved by more than
 * `tolerance` without Pilot having announced the move (expect()). During an announced move the
 * pointer is Pilot's until it reaches the target (plus a short settle) or the grace runs out.
 */
export function createTakeoverDetector({ tolerance = PILOT_LIMITS.tolerance, graceMs = PILOT_LIMITS.pilotMoveGraceMs, now = Date.now } = {}) {
  let baseline = null;
  let expected = null;
  let graceUntil = 0;
  const far = (a, b) => Math.hypot(a.x - b.x, a.y - b.y) > tolerance;
  return {
    reset(point = null) { baseline = point; expected = null; graceUntil = 0; },
    expect(point, ms = graceMs) { expected = point; graceUntil = now() + ms; },
    sample(point) {
      if (!point || !Number.isFinite(point.x) || !Number.isFinite(point.y)) return false;
      if (!baseline) { baseline = point; return false; }
      if (now() < graceUntil) {
        // Arrived where Pilot said: a moment to settle, then movement is the person's again.
        if (expected && !far(point, expected)) graceUntil = Math.min(graceUntil, now() + 100);
        baseline = point;
        return false;
      }
      expected = null;
      const moved = far(point, baseline);
      baseline = point;
      return moved;
    },
  };
}

/**
 * Push to talk from key-down events only. press() returns "down", "up" or null (a repeat);
 * tick() (every poll) returns "up" when a held, repeating shortcut was let go or talking ran too long.
 */
export function createPushToTalk({ now = Date.now, repeatMs = PILOT_LIMITS.repeatMs, releaseGapMs = PILOT_LIMITS.releaseGapMs, maxMs = PILOT_LIMITS.talkMaxMs } = {}) {
  let down = false;
  let lastEvent = Number.NEGATIVE_INFINITY;
  let startedAt = 0;
  let repeats = 0;
  return {
    get active() { return down; },
    press() {
      const at = now();
      const gap = at - lastEvent;
      lastEvent = at;
      if (down && gap < repeatMs) { repeats += 1; return null; }
      if (!down) { down = true; startedAt = at; repeats = 0; return "down"; }
      down = false;
      return "up";
    },
    tick() {
      if (!down) return null;
      const at = now();
      if ((repeats > 0 && at - lastEvent > releaseGapMs) || at - startedAt >= maxMs) { down = false; return "up"; }
      return null;
    },
    cancel() { const was = down; down = false; return was ? "up" : null; },
  };
}

/** The pill's answer from its page title, only for this pill's token. */
export function parsePillTitle(title, token) {
  const match = /^pilot-pill:([A-Za-z0-9]{8,64}):(now|cancel)$/.exec(String(title || ""));
  return match && token && match[1] === token ? match[2] : null;
}

export const clampCountdown = (ms) => Math.round(Math.min(PILOT_LIMITS.confirmMaxMs, Math.max(PILOT_LIMITS.confirmMinMs, Number(ms) > 0 ? Number(ms) : PILOT_LIMITS.confirmDefaultMs)));

/**
 * One confirmation: resolves { go, via } once. Timeout → { go: false, via: "timeout" } (safer than going ahead).
 */
export function createConfirmation({ countdownMs, setTimer = setTimeout, clearTimer = clearTimeout }) {
  let settle;
  let done = false;
  const promise = new Promise((resolve) => { settle = resolve; });
  const timer = setTimer(() => finish("timeout"), clampCountdown(countdownMs));
  function finish(via) {
    if (done) return false;
    done = true;
    clearTimer(timer);
    settle({ go: via === "now", via });
    return true;
  }
  return { promise, finish, get done() { return done; } };
}

const randomToken = () => Array.from({ length: 24 }, () => "abcdefghijklmnopqrstuvwxyz0123456789"[Math.floor(Math.random() * 36)]).join("");

// ----- the host (Electron) -----

/**
 * deps: { BrowserWindow, globalShortcut, screen, platform, tell(event, detail), captureScreen(options) (the
 * consented screenshot path, core.mjs), lastCaptureDisplay() (the display that screenshot showed),
 * readInputSources?() → Promise<string>, now?, setInterval?, clearInterval?, setTimeout?, clearTimeout? }
 */
export function createPilotHost(deps) {
  const { BrowserWindow, globalShortcut, screen, platform } = deps;
  const now = deps.now ?? Date.now;
  const every = deps.setInterval ?? setInterval;
  const stopEvery = deps.clearInterval ?? clearInterval;
  const setTimer = deps.setTimeout ?? setTimeout;
  const clearTimer = deps.clearTimeout ?? clearTimeout;
  const tell = (event, detail) => { try { deps.tell?.(event, detail); } catch { /* the page may be gone */ } };

  const pilotWindows = new Set();
  let overlay = null;
  let overlayReady = false;
  let overlayQueue = [];
  let overlayDisplayId = null;
  let pill = null;
  let run = { active: false, mode: "background" };
  let poll = null;
  let escapeRegistered = false;
  let lastUserInput = 0;
  const esc = createEscDetector({ now });
  const takeover = createTakeoverDetector({ now });
  const talk = createPushToTalk({ now });
  let talkShortcut = { accelerator: null, enabled: false, registered: false, error: null };

  // ----- windows -----

  function displayFor(id) {
    const all = screen.getAllDisplays();
    return all.find((display) => String(display.id) === String(id)) ?? screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
  }

  function hardenWindow(window) {
    pilotWindows.add(window);
    window.on("closed", () => pilotWindows.delete(window));
    // Not in Pilot's own frames (Windows 10 2004+ excludes it; macOS hides it from most capture; Linux can't).
    try { window.setContentProtection(true); } catch { /* not on this system */ }
    window.setAlwaysOnTop(true, "screen-saver");
    if (platform === "darwin") { try { window.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true }); } catch { /* older macOS */ } }
    // These pages never navigate.
    window.webContents.on("will-navigate", (event) => event.preventDefault());
    window.webContents.setWindowOpenHandler?.(() => ({ action: "deny" }));
  }

  const windowOptions = (bounds, extra) => ({
    ...bounds, show: false, frame: false, transparent: true, backgroundColor: "#00000000", hasShadow: false,
    resizable: false, movable: false, minimizable: false, maximizable: false, fullscreenable: false, skipTaskbar: true,
    alwaysOnTop: true, title: "HANNAH Pilot", enableLargerThanScreen: true,
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, backgroundThrottling: false },
    ...extra,
  });

  function ensureOverlay(displayId) {
    const display = displayFor(displayId ?? overlayDisplayId);
    overlayDisplayId = String(display.id);
    if (overlay && !overlay.isDestroyed()) {
      const current = overlay.getBounds();
      const want = display.bounds;
      if (current.x !== want.x || current.y !== want.y || current.width !== want.width || current.height !== want.height) overlay.setBounds(want);
      return overlay;
    }
    const window = new BrowserWindow(windowOptions(display.bounds, { focusable: false }));
    hardenWindow(window);
    // Click-through: every click and scroll goes to the app underneath.
    window.setIgnoreMouseEvents(true, { forward: true });
    overlay = window;
    overlayReady = false;
    window.webContents.once("did-finish-load", () => {
      overlayReady = true;
      for (const payload of overlayQueue.splice(0)) send(payload);
    });
    window.on("closed", () => { if (overlay === window) { overlay = null; overlayReady = false; overlayQueue = []; } });
    void window.loadURL(pageUrl(OVERLAY_HTML));
    return window;
  }

  function send(payload) {
    if (!overlay || overlay.isDestroyed()) return;
    if (!overlayReady) { overlayQueue = [...overlayQueue, payload].slice(-50); return; }
    void overlay.webContents.executeJavaScript(`window.pilotOverlay && window.pilotOverlay(${JSON.stringify(payload)})`).catch(() => undefined);
  }

  function overlayMessage({ message, frame, still } = {}) {
    if (!message || typeof message.kind !== "string") return { shown: false };
    if (message.kind === "hide") {
      if (overlay && !overlay.isDestroyed()) { send({ message }); overlay.hide(); }
      return { shown: false };
    }
    const window = ensureOverlay(frame?.displayId);
    const size = frame && Number(frame.width) > 0 && Number(frame.height) > 0 ? { width: Number(frame.width), height: Number(frame.height) } : null;
    send({ message, frame: size, still: still === true });
    if (!window.isVisible()) window.showInactive();
    return { shown: true, displayId: overlayDisplayId };
  }

  // ----- confirmation pill -----

  function closePill() {
    const current = pill;
    pill = null;
    if (current?.window && !current.window.isDestroyed()) current.window.close();
    return current;
  }

  function answerPill(via) {
    const current = closePill();
    current?.confirmation.finish(via);
  }

  function confirm({ summary, countdownMs, displayId } = {}) {
    // One at a time: a newer question replaces (and cancels) an older one.
    if (pill) answerPill("replaced");
    const token = randomToken();
    const ms = clampCountdown(countdownMs);
    const confirmation = createConfirmation({ countdownMs: ms, setTimer, clearTimer });
    const display = displayFor(displayId ?? overlayDisplayId);
    const area = display.workArea ?? display.bounds;
    const width = Math.min(520, area.width - 16);
    const height = 64;
    const bounds = { x: Math.round(area.x + (area.width - width) / 2), y: Math.round(area.y + area.height - height - 72), width, height };
    // Focusable so Enter and Esc work once you click it, but shown without taking focus: the app Pilot is
    // working in stays in front (computer control checks that before acting).
    const window = new BrowserWindow(windowOptions(bounds, { focusable: true }));
    hardenWindow(window);
    pill = { token, window, confirmation };
    window.on("page-title-updated", (event, title) => {
      event.preventDefault();
      const via = parsePillTitle(title, token);
      if (via && pill?.token === token) answerPill(via);
    });
    window.on("closed", () => { if (pill?.token === token) { pill = null; confirmation.finish("cancel"); } });
    window.webContents.once("did-finish-load", () => {
      if (window.isDestroyed() || confirmation.done) return;
      void window.webContents.executeJavaScript(`window.pilotPill(${JSON.stringify({ summary: String(summary || "").slice(0, 400), countdownMs: ms, token })})`).catch(() => undefined);
      window.showInactive();
    });
    void window.loadURL(pageUrl(PILL_HTML));
    confirmation.promise.then(() => { if (pill?.token === token) closePill(); });
    return confirmation.promise;
  }

  // ----- run state, Esc twice, takeover, push to talk -----

  function stopAll(reason = "esc-twice") {
    if (pill) answerPill("cancel");
    const ended = talk.cancel();
    if (ended) tell(PILOT_EVENTS.pushToTalk, { phase: "up", cancelled: true });
    tell(PILOT_EVENTS.stop, { reason });
    return { stopped: true };
  }

  function onEscape() {
    // A question on screen: the first Esc answers it (Cancel).
    if (pill) answerPill("cancel");
    if (esc.press()) stopAll("esc-twice");
  }

  function setEscape(on) {
    if (on && !escapeRegistered) {
      escapeRegistered = globalShortcut.register("Escape", onEscape);
    } else if (!on && escapeRegistered) {
      globalShortcut.unregister("Escape");
      escapeRegistered = false;
      esc.reset();
    }
  }

  function cursor() {
    try { return screen.getCursorScreenPoint(); } catch { return null; }
  }

  function onPoll() {
    if (talk.active) {
      const phase = talk.tick();
      if (phase) pushToTalkEvent(phase);
    }
    if (run.active && (run.mode === "drive" || run.mode === "dry-run") && takeover.sample(cursor())) {
      if (now() - lastUserInput >= PILOT_LIMITS.userInputEveryMs) {
        lastUserInput = now();
        tell(PILOT_EVENTS.userInput, { kind: "pointer", at: now() });
      }
    }
    if (!run.active && !talk.active) stopPolling();
  }

  function startPolling() {
    if (!poll) poll = every(onPoll, PILOT_LIMITS.pollMs);
  }
  function stopPolling() {
    if (poll) { stopEvery(poll); poll = null; }
  }

  function runState({ active, mode } = {}) {
    run = { active: active === true, mode: ["dry-run", "background", "drive", "guide"].includes(mode) ? mode : "background" };
    setEscape(run.active);
    if (run.active) {
      takeover.reset(cursor());
      startPolling();
    } else {
      if (pill) answerPill("cancel");
      if (!talk.active) stopPolling();
    }
    return { active: run.active, mode: run.mode, escape: escapeRegistered };
  }

  function expectPointer({ x, y, frame, displayId, durationMs } = {}) {
    if (!frame || !(Number(frame.width) > 0) || !Number.isFinite(Number(x)) || !Number.isFinite(Number(y))) return { expected: false };
    const display = displayFor(displayId ?? frame.displayId);
    takeover.expect(frameToDip({ x: Number(x), y: Number(y) }, frame, display.bounds), Math.min(5000, Math.max(200, Number(durationMs) || PILOT_LIMITS.pilotMoveGraceMs)));
    return { expected: true };
  }

  function pushToTalkEvent(phase) {
    const point = cursor();
    const display = point ? screen.getDisplayNearestPoint(point) : null;
    tell(PILOT_EVENTS.pushToTalk, { phase, ...(point ? { pointer: { x: point.x, y: point.y }, displayId: String(display?.id ?? "") } : {}) });
  }

  function onTalkShortcut() {
    const phase = talk.press();
    if (!phase) return;
    if (phase === "down") startPolling();
    pushToTalkEvent(phase);
  }

  async function defaultAccelerator() {
    if (platform !== "darwin" || !deps.readInputSources) return defaultPushToTalk({ platform });
    const output = await deps.readInputSources().catch(() => "");
    return defaultPushToTalk({ platform, inputSources: countInputSources(output) });
  }

  /** enabled: register the talk shortcut (Pilot set up); accelerator: the person's choice, or null for the default. */
  async function configure({ enabled, pushToTalk } = {}) {
    if (talkShortcut.registered && talkShortcut.accelerator) globalShortcut.unregister(talkShortcut.accelerator);
    const wanted = pushToTalk ? validAccelerator(pushToTalk) : null;
    if (pushToTalk && !wanted) {
      talkShortcut = { accelerator: null, enabled: enabled === true, registered: false, error: `“${String(pushToTalk).slice(0, 60)}” isn't a shortcut HANNAH can use. Use modifiers and one key, such as Control+Shift+Space.` };
      return info();
    }
    if (enabled !== true) {
      talkShortcut = { accelerator: wanted ?? talkShortcut.accelerator, enabled: false, registered: false, error: null };
      return info();
    }
    let accelerator = wanted ?? await defaultAccelerator();
    let registered = false;
    try { registered = globalShortcut.register(accelerator, onTalkShortcut); } catch { registered = false; }
    // Control+Space is taken (an input-source switch, an IME, another app): the documented fallback.
    if (!registered && !wanted && accelerator === "Control+Space") {
      accelerator = "Control+Shift+Space";
      try { registered = globalShortcut.register(accelerator, onTalkShortcut); } catch { registered = false; }
    }
    talkShortcut = { accelerator, enabled: true, registered, error: registered ? null : `Another app holds ${accelerator}. Pick another talk shortcut in Settings → Pilot.` };
    return info();
  }

  function info() {
    return {
      platform,
      pushToTalk: { ...talkShortcut, behavior: PUSH_TO_TALK_BEHAVIOR },
      run: { ...run, escape: escapeRegistered },
      overlay: { open: Boolean(overlay && !overlay.isDestroyed()), displayId: overlayDisplayId },
      // Windows excludes protected windows from capture; macOS mostly does; Linux can't.
      hiddenFromCapture: platform === "win32" || platform === "darwin",
      takeover: "pointer",
      confirmTimeout: "cancel",
    };
  }

  function describeDisplay(display) {
    if (!display) return null;
    let actRect = display.bounds;
    // Windows: computer control (UI Automation, a per-monitor DPI aware helper) speaks physical pixels.
    if (platform === "win32" && typeof screen.dipToScreenRect === "function") {
      try { actRect = screen.dipToScreenRect(null, display.bounds); } catch { actRect = display.bounds; }
    }
    return { id: String(display.id), bounds: display.bounds, scaleFactor: display.scaleFactor ?? 1, actRect };
  }

  /** A screenshot through the consented path (core.mjs captureScreen), with the display it shows. */
  async function capture({ reason } = {}) {
    const shot = await deps.captureScreen({ reason: String(reason || "carry out what you asked HANNAH Pilot to do").slice(0, 200) });
    return { ...shot, display: describeDisplay(deps.lastCaptureDisplay?.()) };
  }

  function close() {
    stopPolling();
    setEscape(false);
    if (talkShortcut.registered && talkShortcut.accelerator) { try { globalShortcut.unregister(talkShortcut.accelerator); } catch { /* quitting */ } }
    if (pill) answerPill("cancel");
    if (overlay && !overlay.isDestroyed()) overlay.close();
  }

  return {
    // Bridged to the page (plugin.mjs).
    pilotHostInfo: async () => info(),
    pilotConfigure: (options) => configure(options),
    pilotRunState: async (options) => runState(options),
    pilotOverlay: async (options) => overlayMessage(options),
    pilotConfirm: async (options) => confirm(options),
    pilotCapture: (options) => capture(options),
    pilotExpectPointer: async (options) => expectPointer(options),
    // Main process only.
    stopAll,
    close,
    /** Windows hides a protected window from capture itself, so the screenshot needn't hide the overlay. */
    keepsVisibleDuringCapture: (window) => platform === "win32" && pilotWindows.has(window),
    isPilotWindow: (window) => pilotWindows.has(window),
  };
}
