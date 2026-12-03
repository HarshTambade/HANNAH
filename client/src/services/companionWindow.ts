/**
 * The companion window: HANNAH on her own, in a small window that floats
 * over other apps (desktop app, from the tray) or in a browser tab at
 * /companion.
 *
 * - Bounds: clampCompanionBounds keeps the window inside the screen's work
 *   area and within its size limits. The desktop app (electron-main.ts) has a
 *   copy of that function, because the Electron build copies main.ts on its
 *   own; a test checks the two copies are identical.
 * - View: open, minimized (just a small bubble) or hidden, persisted here.
 * - State: the main HANNAH window sends what she's doing over a
 *   BroadcastChannel; the companion window runs its own state machine on it.
 */
import { useEffect, useRef } from "react";
import { DEFAULT_SIGNALS, type CompanionSignals } from "./avatar/companionState";

export type Bounds = { x: number; y: number; width: number; height: number };

export const COMPANION_MIN = { width: 160, height: 200 };
export const COMPANION_MAX = { width: 720, height: 900 };
export const COMPANION_DEFAULT_SIZE = { width: 280, height: 360 };

// BEGIN clampCompanionBounds (keep identical to the copy in electron-main.ts)
function clampCompanionBounds(bounds: { x: number; y: number; width: number; height: number }, area: { x: number; y: number; width: number; height: number }) {
  const finite = (value: number, fallback: number) => (Number.isFinite(value) ? value : fallback);
  const width = Math.round(Math.min(Math.max(finite(bounds.width, 280), 160), 720, Math.max(area.width, 160)));
  const height = Math.round(Math.min(Math.max(finite(bounds.height, 360), 200), 900, Math.max(area.height, 200)));
  const x = Math.round(Math.min(Math.max(finite(bounds.x, area.x + area.width - width - 24), area.x), area.x + Math.max(0, area.width - width)));
  const y = Math.round(Math.min(Math.max(finite(bounds.y, area.y + area.height - height - 24), area.y), area.y + Math.max(0, area.height - height)));
  return { x, y, width, height };
}
// END clampCompanionBounds

export { clampCompanionBounds };

/** Where the window first opens: bottom right of the work area, 24 px in. */
export function defaultCompanionBounds(area: Bounds): Bounds {
  return clampCompanionBounds({ x: Number.NaN, y: Number.NaN, ...COMPANION_DEFAULT_SIZE }, area);
}

/** Saved bounds if they are usable, clamped to the work area; the default otherwise. */
export function restoreCompanionBounds(saved: unknown, area: Bounds): Bounds {
  if (!saved || typeof saved !== "object") return defaultCompanionBounds(area);
  const value = saved as Record<string, unknown>;
  const numbers = ["x", "y", "width", "height"].every((key) => typeof value[key] === "number" && Number.isFinite(value[key]));
  return numbers ? clampCompanionBounds(value as Bounds, area) : defaultCompanionBounds(area);
}

// ---------- view: open, minimized, hidden ----------

export type CompanionView = "open" | "minimized" | "hidden";
export type CompanionViewAction = "minimize" | "restore" | "hide" | "show" | "toggle-minimized";

export function nextCompanionView(view: CompanionView, action: CompanionViewAction): CompanionView {
  switch (action) {
    case "minimize": return view === "hidden" ? "hidden" : "minimized";
    case "restore": return view === "hidden" ? "hidden" : "open";
    case "toggle-minimized": return view === "open" ? "minimized" : view === "minimized" ? "open" : "hidden";
    case "hide": return "hidden";
    case "show": return "open";
  }
}

export const COMPANION_VIEW_KEY = "hannah.companion.window.view";

export function readCompanionView(store: Pick<Storage, "getItem"> | null = safeStorage()): CompanionView {
  try {
    const value = store?.getItem(COMPANION_VIEW_KEY);
    return value === "minimized" || value === "hidden" || value === "open" ? value : "open";
  } catch {
    return "open";
  }
}

export function saveCompanionView(view: CompanionView, store: Pick<Storage, "setItem"> | null = safeStorage()) {
  try {
    store?.setItem(COMPANION_VIEW_KEY, view);
    return true;
  } catch {
    return false;
  }
}

function safeStorage(): Storage | null {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

/**
 * The desktop app's frameless companion window has no title bar buttons. The
 * page asks the app to hide (close) it by setting this hash, with a counter
 * after it so a second click still changes the hash and is seen even if the
 * first one was never cleared; electron-main.ts acts only on
 * /^#companion-hide(-\d{1,12})?$/. Minimize is not a window command: an OS-
 * minimized window with no taskbar entry can't be brought back on Windows or
 * Linux, so the page shrinks her to its in-page bubble instead.
 */
export const DESKTOP_HIDE_HASH = "#companion-hide";
export const DESKTOP_HIDE_PATTERN = /^#companion-hide(-\d{1,12})?$/;
let hideCount = 0;
export function desktopHideHash() {
  hideCount = (hideCount + 1) % 1_000_000_000_000;
  return `${DESKTOP_HIDE_HASH}-${hideCount}`;
}

/** Whether a view action is handled by the desktop window itself rather than by the page. */
export function desktopWindowHandles(action: CompanionViewAction) {
  return action === "hide";
}

/** Whether this page runs in the desktop app's companion window (opened with ?desktop=1). */
export function inDesktopCompanionWindow(search: string) {
  return new URLSearchParams(search).get("desktop") === "1";
}

// ---------- the main window tells the companion window what HANNAH is doing ----------

export const COMPANION_CHANNEL = "hannah-companion";
type SharedSignals = Omit<CompanionSignals, "windowHidden" | "idleMs"> & { idleSince: number };
export type CompanionMessage = { type: "signals"; signals: SharedSignals } | { type: "hello" };

/** Validate a message from the channel; anything malformed is null. */
export function readCompanionMessage(data: unknown): CompanionMessage | null {
  if (!data || typeof data !== "object") return null;
  const message = data as Record<string, unknown>;
  if (message.type === "hello") return { type: "hello" };
  if (message.type !== "signals" || !message.signals || typeof message.signals !== "object") return null;
  const raw = message.signals as Record<string, unknown>;
  const flag = (key: keyof SharedSignals) => raw[key] === true;
  const emotions = ["happy", "sad", "angry", "neutral", "surprised", "thinking"];
  return {
    type: "signals",
    signals: {
      listening: flag("listening"), thinking: flag("thinking"), speaking: flag("speaking"),
      agentTaskRunning: flag("agentTaskRunning"), explaining: flag("explaining"),
      waitingApproval: flag("waitingApproval"), error: flag("error"),
      emotion: emotions.includes(raw.emotion as string) ? raw.emotion as CompanionSignals["emotion"] : "neutral",
      idleSince: typeof raw.idleSince === "number" && Number.isFinite(raw.idleSince) ? raw.idleSince : Date.now(),
    },
  };
}

/** Signals to share, from the main window's own signals. */
export function shareableSignals(signals: CompanionSignals, now = Date.now()): SharedSignals {
  const { windowHidden: _hidden, idleMs, ...rest } = signals;
  return { ...rest, idleSince: now - idleMs };
}

/** The companion window's signals from what the main window shared and its own visibility. */
export function signalsFromShared(shared: SharedSignals | null, windowHidden: boolean, now = Date.now()): CompanionSignals {
  if (!shared) return { ...DEFAULT_SIGNALS, windowHidden };
  const { idleSince, ...rest } = shared;
  return { ...rest, idleMs: Math.max(0, now - idleSince), windowHidden };
}

/** Open the channel, or null where BroadcastChannel doesn't exist. */
export function openCompanionChannel(onMessage: (message: CompanionMessage) => void): { post: (message: CompanionMessage) => void; close: () => void } | null {
  if (typeof BroadcastChannel === "undefined") return null;
  try {
    const channel = new BroadcastChannel(COMPANION_CHANNEL);
    channel.onmessage = (event) => {
      const message = readCompanionMessage(event.data);
      if (message) onMessage(message);
    };
    return {
      post: (message) => { try { channel.postMessage(message); } catch { /* closed */ } },
      close: () => channel.close(),
    };
  } catch {
    return null;
  }
}

/**
 * Main window: share the companion signals with any open companion window,
 * on every change and whenever one says hello. Does nothing without BroadcastChannel.
 */
export function useShareCompanionSignals(signals: Omit<CompanionSignals, "idleMs">, lastInteractionAt: number) {
  const latest = useRef<SharedSignals | null>(null);
  const channel = useRef<ReturnType<typeof openCompanionChannel>>(null);
  const { windowHidden: _windowHidden, ...rest } = signals;
  const message: SharedSignals = { ...rest, idleSince: lastInteractionAt };
  const key = JSON.stringify(message);
  useEffect(() => {
    channel.current = openCompanionChannel((incoming) => {
      if (incoming.type === "hello" && latest.current) channel.current?.post({ type: "signals", signals: latest.current });
    });
    return () => {
      channel.current?.close();
      channel.current = null;
    };
  }, []);
  useEffect(() => {
    latest.current = JSON.parse(key) as SharedSignals;
    channel.current?.post({ type: "signals", signals: latest.current });
  }, [key]);
}
