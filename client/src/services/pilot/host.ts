/**
 * HANNAH Pilot's desktop host, renderer side (docs/PILOT.md): the PilotHost the engine runs on, built on
 * the HannahDesktop plugin. The main-process half is plugins/desktop-tools/electron/dist/pilot-host.mjs.
 *
 *  - observe: computer control's observation (observeScreen) plus, when asked, a frame from the consented
 *    screenshot path, cut to at most 1280 px wide (JPEG) and change-gated (a frame that looks the same as
 *    the last one is marked changed: false). Private mode blacks out everything but the chosen app's window
 *    and refuses, rather than share the whole screen, when that window isn't visible on the captured display.
 *    Once a frame has been seen, every coordinate in an observation (window and element frames) is in
 *    screenshot pixels, like the commands.
 *  - perform: each command becomes one controlAct (or opening an app or link) inside a control session and
 *    task created on demand, so the session dialog and every policy.mjs confirmation still apply.
 *    Background never moves the pointer; Drive needs "Allow Drive mode".
 *  - overlay, confirm, Esc twice, takeover and the talk shortcut go to and come from the main process.
 *
 * Nothing here sends a frame before the person has accepted the disclosure (PILOT_DISCLOSURE_KEY).
 */
import {
  hannahDesktop,
  type ControlActRequest, type ControlObservation, type HannahDesktopPlugin, type PilotDisplay, type PilotFrameRef,
} from "../DesktopFiles";
import { pilotAvailableHere } from "../../components/pilot/availability";
import { liteModeActive } from "../performanceMode";
import { createPilotEngine } from "./engine";
import type { OverlayMessage, PilotCommand, PilotHost, PilotMode, PilotObservation, PilotRun, Point } from "./protocol";
import { PILOT_MODES } from "./protocol";
import { registerPilotEngine } from "./registry";

// ----- events from the main process (pilot-host.mjs PILOT_EVENTS) -----

export const PILOT_STOP_EVENT = "hannah:pilot-stop";
export const PILOT_USER_INPUT_EVENT = "hannah:pilot-user-input";
export const PILOT_PUSH_TO_TALK_EVENT = "hannah:pilot-push-to-talk";

// ----- settings kept on this device -----

export const PILOT_DISCLOSURE_KEY = "hannah.pilot.disclosure.v1";
export const PILOT_KEYS = {
  allowDrive: "hannah.pilot.allowDrive",
  defaultMode: "hannah.pilot.defaultMode",
  speakReplies: "hannah.pilot.speakReplies",
  privateMode: "hannah.pilot.privateMode",
  privateApp: "hannah.pilot.privateApp",
  pushToTalk: "hannah.pilot.pushToTalk",
} as const;

type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;
const browserStore = (): Store | null => { try { return typeof localStorage === "undefined" ? null : localStorage; } catch { return null; } };

export type PilotPrefs = {
  disclosureAccepted: boolean;
  allowDrive: boolean;
  defaultMode: PilotMode;
  speakReplies: boolean;
  /** Share one app only. */
  privateMode: boolean;
  privateApp: string | null;
  /** "" = the default shortcut, "off" = no talk shortcut, else an Electron accelerator. */
  pushToTalk: string;
};

export function readPilotPrefs(store: Store | null = browserStore()): PilotPrefs {
  const get = (key: string) => { try { return store?.getItem(key) ?? null; } catch { return null; } };
  const mode = get(PILOT_KEYS.defaultMode) as PilotMode | null;
  const allowDrive = get(PILOT_KEYS.allowDrive) === "1";
  return {
    disclosureAccepted: Boolean(get(PILOT_DISCLOSURE_KEY)),
    allowDrive,
    // Drive as the default only while Drive is allowed.
    defaultMode: mode && PILOT_MODES.includes(mode) && (mode !== "drive" || allowDrive) ? mode : "background",
    speakReplies: ["true", "1"].includes(get(PILOT_KEYS.speakReplies) ?? ""),
    privateMode: get(PILOT_KEYS.privateMode) === "1",
    privateApp: (get(PILOT_KEYS.privateApp) || "").trim().slice(0, 120) || null,
    pushToTalk: (get(PILOT_KEYS.pushToTalk) || "").trim().slice(0, 60),
  };
}

export function writePilotPref(key: (typeof PILOT_KEYS)[keyof typeof PILOT_KEYS], value: string | boolean | null, store: Store | null = browserStore()) {
  try {
    if (value === null || value === false || value === "") store?.removeItem(key);
    else store?.setItem(key, value === true ? "1" : value);
  } catch { /* private browsing: it applies for this session only */ }
}

export function acceptPilotDisclosure(store: Store | null = browserStore(), now = Date.now) {
  try { store?.setItem(PILOT_DISCLOSURE_KEY, String(now())); } catch { /* asked again next time */ }
}

/** The one sentence Pilot shows before the first frame is ever sent. */
export function pilotDisclosureText(provider: string | null | undefined) {
  return `HANNAH sends your screen, your voice and the text of the app you are using to ${provider?.trim() || "your AI provider"} while Pilot is running.`;
}

// ----- where Pilot runs (desktop app only; components/pilot/availability.ts) -----

export { pilotAvailableHere };

// ----- geometry (pure; exported for tests) -----

export type Rect = { x: number; y: number; width: number; height: number };
/** The frame the model saw (after downscaling) and the display it shows. */
export type FrameGeometry = { width: number; height: number; display: PilotDisplay };

export const MAX_FRAME_WIDTH = 1280;

/** Scale down to at most `max` pixels wide, keeping the aspect ratio. */
export function fitWithin(width: number, height: number, max = MAX_FRAME_WIDTH) {
  if (!(width > 0) || !(height > 0)) return { width: 0, height: 0 };
  if (width <= max) return { width: Math.round(width), height: Math.round(height) };
  return { width: max, height: Math.max(1, Math.round(height * max / width)) };
}

/** Screenshot pixels → computer control's coordinates (DIP; physical pixels on Windows). */
export function frameToAct(point: Point, geometry: FrameGeometry): Point {
  const area = geometry.display.actRect;
  return { x: Math.round(area.x + point.x * area.width / geometry.width), y: Math.round(area.y + point.y * area.height / geometry.height) };
}

/** Computer control's coordinates → screenshot pixels. */
export function actToFrame(point: Point, geometry: FrameGeometry): Point {
  const area = geometry.display.actRect;
  return { x: Math.round((point.x - area.x) * geometry.width / area.width), y: Math.round((point.y - area.y) * geometry.height / area.height) };
}

export function actRectToFrame(rect: Rect, geometry: FrameGeometry): Rect {
  const from = actToFrame({ x: rect.x, y: rect.y }, geometry);
  const to = actToFrame({ x: rect.x + rect.width, y: rect.y + rect.height }, geometry);
  return { x: from.x, y: from.y, width: to.x - from.x, height: to.y - from.y };
}

/** Screen DIP (the talk shortcut's pointer) → screenshot pixels, or undefined off the captured display. */
export function dipToFrame(point: Point, geometry: FrameGeometry): Point | undefined {
  const area = geometry.display.bounds;
  if (point.x < area.x || point.y < area.y || point.x >= area.x + area.width || point.y >= area.y + area.height) return undefined;
  return { x: Math.round((point.x - area.x) * geometry.width / area.width), y: Math.round((point.y - area.y) * geometry.height / area.height) };
}

/**
 * Private mode: the black rectangles (frame pixels) that cover everything but `visible`. Null when the window
 * doesn't show on this frame at all, so the caller refuses rather than share anything else.
 */
export function privateMasks(visible: Rect, size: { width: number; height: number }): Rect[] | null {
  const left = Math.max(0, Math.floor(visible.x));
  const top = Math.max(0, Math.floor(visible.y));
  const right = Math.min(size.width, Math.ceil(visible.x + visible.width));
  const bottom = Math.min(size.height, Math.ceil(visible.y + visible.height));
  if (right - left < 8 || bottom - top < 8) return null;
  return [
    { x: 0, y: 0, width: size.width, height: top },
    { x: 0, y: bottom, width: size.width, height: size.height - bottom },
    { x: 0, y: top, width: left, height: bottom - top },
    { x: right, y: top, width: size.width - right, height: bottom - top },
  ].filter((rect) => rect.width > 0 && rect.height > 0);
}

const sameApp = (a: string | undefined | null, b: string | undefined | null) => Boolean(a && b && a.trim().toLowerCase() === b.trim().toLowerCase());

/** Every coordinate of an observation in screenshot pixels (window and element frames). */
export function observationInFramePixels(observation: ControlObservation, geometry: FrameGeometry): ControlObservation {
  const map = <T extends { frame?: Rect }>(item: T): T => (item.frame ? { ...item, frame: actRectToFrame(item.frame, geometry) } : item);
  return {
    ...observation,
    window: observation.window ? map(observation.window) : null,
    elements: observation.elements.map(map),
  };
}

// ----- commands → computer control (pure; exported for tests) -----

const MODIFIERS: Record<string, string> = {
  ctrl: "ctrl", control: "ctrl", shift: "shift", alt: "alt", option: "alt", opt: "alt",
  cmd: "cmd", command: "cmd", win: "win", windows: "win", super: "win",
};

/** "press ctrl+shift+t" → key "t" with ctrl and shift. meta is Command on a Mac and the Windows key elsewhere. */
export function normalizeKeys(keys: string[], mac: boolean): { key: string; modifiers: string[] } | null {
  const parts = keys.map((key) => String(key).trim().toLowerCase()).filter(Boolean);
  if (!parts.length) return null;
  const key = parts[parts.length - 1];
  const modifiers: string[] = [];
  for (const part of parts.slice(0, -1)) {
    const name = part === "meta" ? (mac ? "cmd" : "win") : MODIFIERS[part];
    if (!name) return null;
    if (!modifiers.includes(name)) modifiers.push(name);
  }
  return { key: key === "enter" ? "return" : key, modifiers };
}

export type ControlPlan =
  | { kind: "act"; request: Omit<ControlActRequest, "taskId" | "observationId">; pointer?: Point; pointerMs?: number }
  | { kind: "open"; target: string }
  | { kind: "refuse"; message: string };

const POINTER_COMMANDS = new Set<PilotCommand["kind"]>(["move", "click", "double", "drag", "hold-mouse", "release-mouse"]);

/** One gated command as a controlAct request, or why the host won't post it. */
export function toControlAct(command: PilotCommand, context: { mode: PilotMode; elementPath?: string; geometry: FrameGeometry | null; mac: boolean }): ControlPlan {
  const { mode, elementPath, geometry } = context;
  if (mode === "guide") return { kind: "refuse", message: "Guide mode shows the way and never acts." };
  if (mode === "dry-run") return { kind: "refuse", message: "Dry-run posts nothing." };
  if (mode === "background" && POINTER_COMMANDS.has(command.kind)) {
    return { kind: "refuse", message: "Background mode never moves your pointer. Use an element (#N), or switch to Drive mode." };
  }
  const point = (x: number, y: number) => (geometry ? frameToAct({ x, y }, geometry) : null);
  const noFrame: ControlPlan = { kind: "refuse", message: "Pilot hasn't seen the screen yet, so it can't act at a point. Observe with a frame first." };
  const element = (action: ControlActRequest["action"], extra: Partial<ControlActRequest> = {}): ControlPlan => (elementPath
    ? { kind: "act", request: { action, path: elementPath, ...extra } }
    : { kind: "refuse", message: "That element isn't in the latest observation." });
  switch (command.kind) {
    case "press-element": return element("press");
    case "focus-element": return element("focus");
    case "type-element": return element("set-value", { text: command.text });
    case "click": {
      if (command.button === "middle") return { kind: "refuse", message: "Middle clicks aren't supported by computer control here." };
      if (command.count > 2) return { kind: "refuse", message: "Triple clicks aren't supported by computer control here." };
      const at = point(command.x, command.y);
      if (!at) return noFrame;
      const action = command.button === "right" ? "right-click" : command.count === 2 ? "double-click" : "click";
      return { kind: "act", request: { action, x: at.x, y: at.y }, pointer: { x: command.x, y: command.y } };
    }
    case "double": {
      const at = point(command.x, command.y);
      if (!at) return noFrame;
      return { kind: "act", request: { action: "double-click", x: at.x, y: at.y }, pointer: { x: command.x, y: command.y } };
    }
    case "drag": {
      const from = point(command.fromX, command.fromY);
      const to = point(command.toX, command.toY);
      if (!from || !to) return noFrame;
      return { kind: "act", request: { action: "drag", fromX: from.x, fromY: from.y, toX: to.x, toY: to.y }, pointer: { x: command.toX, y: command.toY }, pointerMs: 2500 };
    }
    case "scroll": {
      // Background: scroll where things are, without moving the pointer there.
      if (mode === "background") return { kind: "act", request: { action: "scroll", dx: command.dx, dy: command.dy } };
      const at = point(command.x, command.y);
      if (!at) return noFrame;
      return { kind: "act", request: { action: "scroll", x: at.x, y: at.y, dx: command.dx, dy: command.dy }, pointer: { x: command.x, y: command.y } };
    }
    case "type":
      return command.text ? { kind: "act", request: { action: "type", text: command.text } } : { kind: "refuse", message: "Nothing to type." };
    case "press": {
      const keys = normalizeKeys(command.keys, context.mac);
      return keys ? { kind: "act", request: { action: "key", key: keys.key, modifiers: keys.modifiers } } : { kind: "refuse", message: `“${command.keys.join("+")}” isn't a key HANNAH knows.` };
    }
    case "open":
      return command.target.trim() ? { kind: "open", target: command.target.trim() } : { kind: "refuse", message: "Say what to open." };
    case "move":
      return { kind: "refuse", message: "Computer control here doesn't move the pointer on its own; click, drag or scroll instead." };
    case "hold-key": case "release-key": case "hold-mouse": case "release-mouse":
      return { kind: "refuse", message: "Holding keys or buttons isn't supported by computer control here." };
    default:
      return { kind: "refuse", message: `“${command.kind}” isn't an action the host posts.` };
  }
}

// ----- frames -----

export type FrameImageOps = {
  /** Decode, scale to `output`, black out `masks` (output pixels), encode as JPEG; plus a small fingerprint for change gating. */
  render(input: { base64: string; mediaType: string; width: number; height: number }, output: { width: number; height: number }, masks: Rect[]): Promise<{ base64: string; fingerprint: string }>;
};

/** Canvas implementation (the app's CSP allows data: images). */
export const canvasFrameOps: FrameImageOps = {
  async render(input, output, masks) {
    const image = await new Promise<HTMLImageElement>((resolve, reject) => {
      const element = new Image();
      element.onload = () => resolve(element);
      element.onerror = () => reject(new Error("HANNAH couldn't read the screenshot."));
      element.src = `data:${input.mediaType || "image/jpeg"};base64,${input.base64}`;
    });
    const canvas = document.createElement("canvas");
    canvas.width = output.width;
    canvas.height = output.height;
    const context = canvas.getContext("2d");
    if (!context) throw new Error("HANNAH couldn't prepare the screenshot.");
    context.drawImage(image, 0, 0, output.width, output.height);
    context.fillStyle = "#000";
    for (const mask of masks) context.fillRect(mask.x, mask.y, mask.width, mask.height);
    const base64 = canvas.toDataURL("image/jpeg", 0.72).split(",")[1] ?? "";
    // 32×18 grey levels in 16 steps: the same picture (give or take JPEG noise) gives the same fingerprint.
    const tiny = document.createElement("canvas");
    tiny.width = 32;
    tiny.height = 18;
    const small = tiny.getContext("2d");
    if (!small) return { base64, fingerprint: base64.length.toString(36) };
    small.drawImage(canvas, 0, 0, 32, 18);
    const pixels = small.getImageData(0, 0, 32, 18).data;
    let fingerprint = "";
    for (let index = 0; index < pixels.length; index += 4) fingerprint += Math.round((pixels[index] * 0.3 + pixels[index + 1] * 0.59 + pixels[index + 2] * 0.11) / 17).toString(16);
    return { base64, fingerprint };
  },
};

// ----- the host -----

type PilotDesktop = Pick<HannahDesktopPlugin,
  "controlStatus" | "startControl" | "startControlTask" | "finishControlTask" | "observeScreen" | "controlAct" | "runningApps" | "focusApp" | "openApp" | "browserOpen"
  | "pilotRunState" | "pilotOverlay" | "pilotConfirm" | "pilotCapture" | "pilotExpectPointer">;

export type DesktopPilotHostOptions = {
  desktop?: PilotDesktop;
  events?: Pick<EventTarget, "addEventListener" | "removeEventListener">;
  frames?: FrameImageOps;
  store?: Store | null;
  mac?: boolean;
  /** Reduced motion or HANNAH's lite tier: the overlay companion jumps instead of flying. */
  still?: () => boolean;
  now?: () => number;
};

export type DesktopPilotHost = PilotHost & {
  /** The engine's current run (it tells the main process when Esc twice and takeover apply). */
  syncRun(run: PilotRun | null): void;
  geometry(): FrameGeometry | null;
};

const ACTIVE_STATES = new Set<PilotRun["state"]>(["listening", "planning", "acting", "waiting-confirmation"]);
const errorText = (error: unknown) => (error instanceof Error ? error.message : String(error ?? "unknown error"));
const noSession = (error: unknown) => /NO_SESSION|isn't allowed to control the computer right now/.test(`${(error as { code?: string })?.code ?? ""} ${errorText(error)}`);

function stillByDefault() {
  try {
    return liteModeActive() || (typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches);
  } catch {
    return false;
  }
}

export function desktopPilotHost(options: DesktopPilotHostOptions = {}): DesktopPilotHost {
  const desktop: PilotDesktop = options.desktop ?? hannahDesktop();
  const events = options.events ?? (typeof window === "undefined" ? null : window);
  const frames = options.frames ?? canvasFrameOps;
  const store = options.store === undefined ? browserStore() : options.store;
  const mac = options.mac ?? (typeof navigator !== "undefined" && /Mac/i.test(navigator.platform || navigator.userAgent || ""));
  const still = options.still ?? stillByDefault;
  const now = options.now ?? Date.now;

  let geometry: FrameGeometry | null = null;
  let lastFingerprint: string | null = null;
  let task: { id: string; runId: string | null } | null = null;
  let run: PilotRun | null = null;
  let runActive: { active: boolean; mode: string } = { active: false, mode: "" };

  const frameRef = (): PilotFrameRef | null => (geometry ? { width: geometry.width, height: geometry.height, displayId: geometry.display.id } : null);

  async function ensureSession() {
    const status = await desktop.controlStatus();
    if (!status.available) throw new Error(status.reason || "Controlling apps isn't available on this computer.");
    // The person agrees in the system dialog (control.mjs); declining throws and nothing runs.
    if (status.session.state === "inactive") await desktop.startControl({ reason: "carry out what you ask HANNAH Pilot to do", minutes: 10 });
  }

  /** A session expired mid-run: ask again once (the same system dialog), then retry. */
  async function withSession<T>(call: () => Promise<T>): Promise<T> {
    try {
      return await call();
    } catch (error) {
      if (!noSession(error)) throw error;
      await desktop.startControl({ reason: "carry out what you ask HANNAH Pilot to do", minutes: 10 });
      return call();
    }
  }

  async function ensureTask(): Promise<string> {
    const runId = run?.id ?? null;
    if (task && task.runId === runId) return task.id;
    await ensureSession();
    const created = await desktop.startControlTask({ request: (run?.request || "HANNAH Pilot").slice(0, 1000), plan: [] });
    task = { id: created.id, runId };
    return created.id;
  }

  async function captureFrame(observation: ControlObservation, privateApp: string | null) {
    const shot = await desktop.pilotCapture({ reason: "carry out what you asked HANNAH Pilot to do" });
    if (!shot.display) throw new Error("HANNAH couldn't tell which display the screenshot shows.");
    const size = fitWithin(shot.width, shot.height);
    const next: FrameGeometry = { width: size.width, height: size.height, display: shot.display };
    let masks: Rect[] = [];
    if (privateApp) {
      const windowFrame = observation.window?.frame;
      const minimized = observation.windows.find((item) => item.index === observation.window?.index)?.minimized === true;
      const visible = windowFrame && !minimized ? privateMasks(actRectToFrame(windowFrame, next), size) : null;
      if (!visible) throw new Error(`Private mode: ${privateApp}'s window isn't visible on this screen, so Pilot shares nothing. Bring it to the front, or turn Private mode off.`);
      masks = visible;
    }
    const rendered = await frames.render({ base64: shot.image, mediaType: shot.mediaType, width: shot.width, height: shot.height }, size, masks);
    const changed = rendered.fingerprint !== lastFingerprint;
    lastFingerprint = rendered.fingerprint;
    geometry = next;
    return { base64: rendered.base64, mediaType: "image/jpeg" as const, width: size.width, height: size.height, capturedAt: shot.capturedAt ?? now(), changed };
  }

  async function openTarget(target: string, privateApp: string | null): Promise<{ ok: boolean; message: string }> {
    if (/^https?:\/\//i.test(target)) {
      if (privateApp) return { ok: false, message: `Private mode shares only ${privateApp}; opening a web page would leave it.` };
      // HANNAH's own browser window (it asks the first time).
      const page = await desktop.browserOpen({ url: target, reason: "HANNAH Pilot" });
      return { ok: true, message: `Opened ${page.title || page.url}.` };
    }
    if (/^[a-z][a-z0-9+.-]*:/i.test(target)) return { ok: false, message: "Pilot opens apps and web pages; links like this one aren't supported here yet." };
    if (privateApp && !sameApp(target, privateApp)) return { ok: false, message: `Private mode shares only ${privateApp}.` };
    const { apps } = await desktop.runningApps();
    const running = apps.find((item) => sameApp(item.name, target)) ?? apps.find((item) => item.name.toLowerCase().includes(target.toLowerCase()));
    if (running) {
      const taskId = await ensureTask();
      const result = await withSession(() => desktop.focusApp({ app: running.name, taskId }));
      return { ok: result.frontmost, message: result.frontmost ? `${result.app} is in front.` : `${result.app} didn't come to the front.` };
    }
    // Opening an app asks first unless the person said "always" for it (core.mjs).
    const launch = await desktop.openApp({ name: target });
    return { ok: launch.verified !== false, message: launch.outcome };
  }

  const listen = <T,>(name: string, listener: (detail: T) => void) => {
    if (!events) return () => {};
    const handler = (event: Event) => listener((event as CustomEvent<T>).detail);
    events.addEventListener(name, handler);
    return () => events.removeEventListener(name, handler);
  };

  return {
    async observe({ app, frame }): Promise<PilotObservation> {
      const prefs = readPilotPrefs(store);
      const privateApp = prefs.privateMode ? prefs.privateApp : null;
      if (prefs.privateMode && !privateApp) throw new Error("Private mode is on, but no app is chosen. Pick the app to share on the Pilot screen, or turn Private mode off.");
      if (privateApp && app && !sameApp(app, privateApp)) throw new Error(`Private mode shares only ${privateApp}. Turn Private mode off to work in ${app}.`);
      if (frame && !prefs.disclosureAccepted) throw new Error("Pilot hasn't shown what it shares yet. Open Pilot and read the notice first; nothing was sent.");
      const target = privateApp ?? app;
      const taskId = await ensureTask();
      const observation = await withSession(() => desktop.observeScreen({ taskId, ...(target ? { app: target } : {}) }));
      if (privateApp && !sameApp(observation.app?.name, privateApp)) throw new Error(`Private mode shares only ${privateApp}, and it isn't what Pilot sees. Nothing was sent.`);
      if (!frame) return geometry ? observationInFramePixels(observation, geometry) : observation;
      const captured = await captureFrame(observation, privateApp);
      return { ...observationInFramePixels(observation, geometry!), frame: captured };
    },

    async perform(command, context) {
      const prefs = readPilotPrefs(store);
      if (context.mode === "drive" && !prefs.allowDrive) return { ok: false, message: "Drive mode is off. Turn on “Allow Drive mode” in Settings → Pilot." };
      const plan = toControlAct(command, { mode: context.mode, elementPath: context.elementPath, geometry, mac });
      if (plan.kind === "refuse") return { ok: false, message: plan.message };
      try {
        if (plan.kind === "open") return await openTarget(plan.target, prefs.privateMode ? prefs.privateApp : null);
        const taskId = await ensureTask();
        // Announce Pilot's own pointer move first, so it isn't taken for the person taking over.
        const ref = frameRef();
        if (plan.pointer && ref) await desktop.pilotExpectPointer({ ...plan.pointer, frame: ref, ...(plan.pointerMs ? { durationMs: plan.pointerMs } : {}) }).catch(() => undefined);
        const result = await withSession(() => desktop.controlAct({ taskId, observationId: context.observationId, ...plan.request }));
        return { ok: true, message: result.note, ...(result.verification ? { changed: result.verification.confirmed } : {}) };
      } catch (error) {
        // Declined, refused by policy, stale observation, another window in front: the engine reports it.
        return { ok: false, message: errorText(error) };
      }
    },

    overlay(message: OverlayMessage) {
      void desktop.pilotOverlay({ message, frame: frameRef(), still: still() }).catch(() => undefined);
    },

    async confirm(summary, countdownMs) {
      try {
        const answer = await desktop.pilotConfirm({ summary, countdownMs, ...(geometry ? { displayId: geometry.display.id } : {}) });
        return answer.go === true;
      } catch {
        // No pill, no yes.
        return false;
      }
    },

    onStop(listener) {
      return listen<unknown>(PILOT_STOP_EVENT, () => listener());
    },

    onUserInput(listener) {
      return listen<unknown>(PILOT_USER_INPUT_EVENT, () => listener());
    },

    onPushToTalk(listener) {
      return listen<{ phase?: string; pointer?: Point; displayId?: string }>(PILOT_PUSH_TO_TALK_EVENT, (detail) => {
        if (detail?.phase !== "down" && detail?.phase !== "up") return;
        const pointer = detail.pointer && geometry && (!detail.displayId || detail.displayId === geometry.display.id) ? dipToFrame(detail.pointer, geometry) : undefined;
        listener({ phase: detail.phase, ...(pointer ? { pointer } : {}) });
      });
    },

    async status() {
      if (!pilotAvailableHere()) return { available: false, reason: "Pilot runs in the HANNAH desktop app." };
      try {
        const status = await desktop.controlStatus();
        return { available: status.available, reason: status.available ? null : status.reason };
      } catch (error) {
        return { available: false, reason: errorText(error) };
      }
    },

    syncRun(next) {
      const previous = run;
      run = next;
      const active = Boolean(next && ACTIVE_STATES.has(next.state));
      const mode = next?.mode ?? "";
      if (active !== runActive.active || (active && mode !== runActive.mode)) {
        runActive = { active, mode };
        void desktop.pilotRunState({ active, mode }).catch(() => undefined);
      }
      // A run that ended (or was replaced) closes its control task, with what happened.
      if (!task?.runId) return;
      const ended = next && next.id === task.runId
        ? (ACTIVE_STATES.has(next.state) ? null : next)
        : previous && previous.id === task.runId ? previous : null;
      if (ended || !next || next.id !== task.runId) {
        const id = task.id;
        task = null;
        if (!ended) return;
        const status = ended.state === "done" ? "completed" : "failed";
        void desktop.finishControlTask({ taskId: id, status, summary: ended.summary ?? ended.error ?? ended.state })
          .catch(() => (status === "completed" ? desktop.finishControlTask({ taskId: id, status: "failed", summary: "Finished without a confirmed last step." }) : undefined))
          .catch(() => undefined);
      }
    },

    geometry: () => geometry,
  };
}

// ----- start-up -----

let started = false;

/** The talk shortcut, registered once Pilot is set up (the disclosure accepted) unless turned off. */
export async function configurePilotShortcut(prefs: PilotPrefs = readPilotPrefs()) {
  if (!pilotAvailableHere()) return null;
  const off = prefs.pushToTalk === "off";
  return hannahDesktop().pilotConfigure({ enabled: prefs.disclosureAccepted && !off, pushToTalk: off || !prefs.pushToTalk ? null : prefs.pushToTalk }).catch(() => null);
}

/**
 * Once, at app start, in the desktop app only: create the engine on this host and register it. While the
 * engine is the placeholder (it throws), Pilot is registered as unavailable and that is logged once.
 */
export function initPilotOnDesktop() {
  if (started) return;
  started = true;
  if (!pilotAvailableHere()) {
    registerPilotEngine(null);
    return;
  }
  const host = desktopPilotHost();
  try {
    const engine = createPilotEngine(host, {
      allowDrive: () => readPilotPrefs().allowDrive,
      privateApp: () => { const prefs = readPilotPrefs(); return prefs.privateMode ? prefs.privateApp : null; },
    });
    registerPilotEngine(engine);
    engine.subscribe((current) => host.syncRun(current));
    void configurePilotShortcut();
    void wirePilotCompanions(host);
  } catch (error) {
    registerPilotEngine(null);
    console.info(`HANNAH Pilot isn't available: ${errorText(error)}`);
  }
}

/**
 * Everything that drives the engine from outside the Pilot screen: MCP calls from
 * other agents, Live mode, and the push-to-talk shortcut. Each piece loads on demand
 * and failing to load one leaves the others (and Pilot itself) working.
 */
async function wirePilotCompanions(host: ReturnType<typeof desktopPilotHost>) {
  // One observation path for everyone: the host's own capture (change-gated, Private mode masked).
  const frame = async () => { try { return (await host.observe({ frame: true })).frame ?? null; } catch { return null; } };
  try {
    const mcp = await import("./mcpBridge");
    mcp.setPilotMcpObserver(async () => {
      const observation = await host.observe({ frame: true });
      return { frame: observation.frame ?? null, app: observation.app?.name ?? null };
    });
    mcp.installPilotMcpBridge();
  } catch (error) { console.info(`Pilot over MCP isn't available: ${errorText(error)}`); }
  try {
    const live = await import("./live");
    live.configureLiveSession({ frameSource: frame, observe: () => host.observe({}), onStopSignal: (listener) => host.onStop(listener) });
  } catch (error) { console.info(`Pilot Live isn't available: ${errorText(error)}`); }
  try {
    const voice = await import("./voice");
    voice.bindPushToTalk((listener) => host.onPushToTalk(listener));
  } catch (error) { console.info(`Pilot push to talk isn't available: ${errorText(error)}`); }
}
