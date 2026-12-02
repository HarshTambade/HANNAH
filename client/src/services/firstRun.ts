/**
 * HANNAH OS first run in the desktop app: the steps after GNOME's own setup.
 *
 * The specification's first boot is language, network, account, privacy, AI
 * providers, local model, voice, character, then the desktop. On HANNAH OS,
 * gnome-initial-setup already does language, network and the computer account
 * before the app ever starts, so the app runs the rest, once. Every step can be
 * skipped; the done flag (and the step to resume at) live in localStorage, and
 * when storage throws (private mode, blocked site data) the flag still holds in
 * memory for the rest of this run.
 */
import type { RoutingMode } from "./ModelRouting";

export const FIRST_RUN_STEPS = ["privacy", "providers", "model", "voice", "character", "desktop"] as const;
export type FirstRunStep = (typeof FIRST_RUN_STEPS)[number];

export const FIRST_RUN_TITLES: Record<FirstRunStep, string> = {
  privacy: "Privacy",
  providers: "AI providers",
  model: "Local model",
  voice: "Voice",
  character: "Companion",
  desktop: "Ready",
};

/** Done by gnome-initial-setup before the app starts; listed so the screen can say so. */
export const DONE_BY_GNOME = ["Language", "Network", "Your computer account"] as const;

export const FIRST_RUN_DONE_KEY = "hannah.os.firstRun.done.v1";
export const FIRST_RUN_STEP_KEY = "hannah.os.firstRun.step.v1";
/** Settings → "Run setup again" sends this; a mounted first run opens again (see requestFirstRunAgain). */
export const FIRST_RUN_RESET_EVENT = "hannah:first-run-reset";

export type KeyValueStore = Pick<Storage, "getItem" | "setItem" | "removeItem">;

/** HANNAH OS privacy modes (hannah_os/firstboot.py PRIVACY_MODES, PRIVACY_MEANING). */
export const PRIVACY_MODES = [
  { id: "local", label: "Local", meaning: "Only models on this computer. Nothing leaves it." },
  { id: "private", label: "Private", meaning: "This computer, plus models on servers you run yourself." },
  { id: "cloud", label: "Cloud", meaning: "A cloud model provider answers requests." },
  { id: "hybrid", label: "Hybrid", meaning: "Local first; a cloud model only for what the local model can't do, and only after you approve." },
] as const;
export type PrivacyMode = (typeof PRIVACY_MODES)[number]["id"];

export function isPrivacyMode(value: unknown): value is PrivacyMode {
  return typeof value === "string" && PRIVACY_MODES.some((mode) => mode.id === value);
}

/**
 * The app's own routing mode for a privacy choice (services/ModelRouting.ts).
 * The app can't do "local first, cloud after approval" per request, so hybrid
 * keeps the app on Private, and you pick a cloud model in chat when you want one.
 */
export function routingModeForPrivacy(mode: PrivacyMode): RoutingMode {
  return mode === "cloud" ? "balanced" : "private";
}

const memory = { done: false, step: null as FirstRunStep | null };

/** The browser's localStorage, or null when reading it throws. */
export function defaultStore(): KeyValueStore | null {
  try {
    return typeof window === "undefined" ? null : window.localStorage;
  } catch {
    return null;
  }
}

export function isFirstRunDone(store: KeyValueStore | null = defaultStore()): boolean {
  if (memory.done) return true;
  try {
    return store?.getItem(FIRST_RUN_DONE_KEY) === "1";
  } catch {
    return false;
  }
}

/** Mark the first run finished. Returns whether it was saved (false: kept for this run only). */
export function markFirstRunDone(store: KeyValueStore | null = defaultStore()): boolean {
  memory.done = true;
  memory.step = null;
  try {
    if (!store) return false;
    store.setItem(FIRST_RUN_DONE_KEY, "1");
    store.removeItem(FIRST_RUN_STEP_KEY);
    return true;
  } catch {
    return false;
  }
}

/** Settings → Run setup again. */
export function resetFirstRun(store: KeyValueStore | null = defaultStore()): boolean {
  memory.done = false;
  memory.step = null;
  try {
    if (!store) return false;
    store.removeItem(FIRST_RUN_DONE_KEY);
    store.removeItem(FIRST_RUN_STEP_KEY);
    return true;
  } catch {
    return false;
  }
}

/** The step to resume at (after leaving to ask HANNAH OS for something), else the first. */
export function savedStep(store: KeyValueStore | null = defaultStore()): FirstRunStep {
  let value: string | null = memory.step;
  try {
    value = store?.getItem(FIRST_RUN_STEP_KEY) ?? value;
  } catch { /* the in-memory step */ }
  return (FIRST_RUN_STEPS as readonly string[]).includes(value ?? "") ? value as FirstRunStep : FIRST_RUN_STEPS[0];
}

export function saveStep(step: FirstRunStep, store: KeyValueStore | null = defaultStore()) {
  memory.step = step;
  try {
    store?.setItem(FIRST_RUN_STEP_KEY, step);
  } catch { /* kept in memory */ }
}

export function nextStep(step: FirstRunStep): FirstRunStep | null {
  const index = FIRST_RUN_STEPS.indexOf(step);
  return index >= 0 && index < FIRST_RUN_STEPS.length - 1 ? FIRST_RUN_STEPS[index + 1] : null;
}

export function previousStep(step: FirstRunStep): FirstRunStep | null {
  const index = FIRST_RUN_STEPS.indexOf(step);
  return index > 0 ? FIRST_RUN_STEPS[index - 1] : null;
}

/** Shown only on HANNAH OS (the Intelligence Service answered) and only until it's done. */
export function shouldShowFirstRun(hannahOSAvailable: boolean, store: KeyValueStore | null = defaultStore()): boolean {
  return hannahOSAvailable && !isFirstRunDone(store);
}

/** For tests: forget the in-memory fallback. */
export function resetFirstRunMemory() {
  memory.done = false;
  memory.step = null;
  mountedCount = 0;
  mountListeners.clear();
}

// ---------- the mounted first run ----------

/**
 * Whether a first run (components/firstrun/HannahOSFirstRun) is mounted in
 * this app right now. "Run setup again" only works when one is: without it the
 * reset event has no listener, so Settings says "Not in this build" instead of
 * promising a setup that never opens.
 */
let mountedCount = 0;
const mountListeners = new Set<() => void>();

export const FIRST_RUN_NOT_MOUNTED = "Not in this build: the HANNAH OS setup isn't part of this app yet.";

export function isFirstRunMounted(): boolean {
  return mountedCount > 0;
}

/** For useSyncExternalStore: called when a first run mounts or unmounts. */
export function subscribeFirstRunMount(listener: () => void): () => void {
  mountListeners.add(listener);
  return () => { mountListeners.delete(listener); };
}

/** A first run mounted; call the returned function when it unmounts. */
export function registerFirstRunMount(): () => void {
  mountedCount += 1;
  mountListeners.forEach((listener) => listener());
  let registered = true;
  return () => {
    if (!registered) return;
    registered = false;
    mountedCount -= 1;
    mountListeners.forEach((listener) => listener());
  };
}

export type FirstRunWatch = {
  /** Where the reset event arrives (window in the app). */
  target: EventTarget;
  /** True only when HANNAH OS's Intelligence Service answers. */
  available: () => Promise<boolean>;
  /** Open the first run at this step. */
  open: (step: FirstRunStep) => void;
  store?: KeyValueStore | null;
};

/**
 * What a mounted first run does: registers itself, decides once now, and again
 * whenever Settings sends FIRST_RUN_RESET_EVENT. Returns the cleanup.
 */
export function watchFirstRun({ target, available, open, store }: FirstRunWatch): () => void {
  const unregister = registerFirstRunMount();
  let active = true;
  const decide = async () => {
    let up = false;
    try {
      up = await available();
    } catch {
      up = false;
    }
    const where = store === undefined ? defaultStore() : store;
    if (active && shouldShowFirstRun(up, where)) open(savedStep(where));
  };
  void decide();
  const reopen = () => { void decide(); };
  target.addEventListener(FIRST_RUN_RESET_EVENT, reopen);
  return () => {
    active = false;
    target.removeEventListener(FIRST_RUN_RESET_EVENT, reopen);
    unregister();
  };
}

export type SetupAgainResult = { ok: false; message: string } | { ok: true; saved: boolean; message: string };

/**
 * Settings → Run setup again. Refuses (and changes nothing) when no first run
 * is mounted to hear it; otherwise forgets the done flag and asks the mounted
 * first run to open again.
 */
export function requestFirstRunAgain(target: EventTarget, store: KeyValueStore | null = defaultStore()): SetupAgainResult {
  if (!isFirstRunMounted()) return { ok: false, message: FIRST_RUN_NOT_MOUNTED };
  const saved = resetFirstRun(store);
  target.dispatchEvent(new Event(FIRST_RUN_RESET_EVENT));
  return {
    ok: true,
    saved,
    message: saved ? "Setup opens again now." : "Setup opens again now. This device's storage is blocked, so finishing it only holds for this run.",
  };
}

// ---------- the local-model step ----------

export type ModelSuggestion = {
  name: string;
  installed: boolean;
  reasons: string[];
  /** Approximate, as HANNAH OS labels them (hannah_os/models.py). null when not reported. */
  approxMemoryBytes: number | null;
  approxDownloadBytes: number | null;
  runsOn: string | null;
};

export type ModelAdvice = { suggestions: ModelSuggestion[]; wontFit: Array<{ name: string; reason: string }>; notes: string[] };

const record = (value: unknown): Record<string, unknown> => (value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {});
const strings = (value: unknown) => (Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : []);
const bytes = (value: unknown) => (typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null);

/** HannahOS.recommend()'s answer ({recommendations, wontFit, notes}), checked. Anything malformed is dropped, never guessed. */
export function readModelAdvice(raw: unknown): ModelAdvice {
  const body = record(raw);
  const list = Array.isArray(raw) ? raw : Array.isArray(body.recommendations) ? body.recommendations : Array.isArray(body.models) ? body.models : [];
  const suggestions = list.flatMap((item): ModelSuggestion[] => {
    const entry = record(item);
    const name = [entry.model, entry.name, entry.id].find((value) => typeof value === "string" && value.trim()) as string | undefined;
    if (!name) return [];
    const reasons = strings(entry.reasons);
    if (!reasons.length && typeof entry.reason === "string") reasons.push(entry.reason);
    return [{ name, installed: entry.installed === true, reasons, approxMemoryBytes: bytes(entry.approxMemory), approxDownloadBytes: bytes(entry.approxDownload), runsOn: typeof entry.runsOn === "string" ? entry.runsOn : null }];
  });
  const wontFit = (Array.isArray(body.wontFit) ? body.wontFit : []).flatMap((item) => {
    const entry = record(item);
    return typeof entry.model === "string" ? [{ name: entry.model, reason: typeof entry.reason === "string" ? entry.reason : "" }] : [];
  });
  return { suggestions, wontFit, notes: strings(body.notes) };
}

/** The request the local-model step fills into This computer's Ask box. HANNAH OS plans it; you approve it. */
export function installModelRequest(name: string) {
  return `Download and set up the local model ${name.slice(0, 200)}`;
}
