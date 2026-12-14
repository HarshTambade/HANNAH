/**
 * The user's companion preferences, kept in this browser's localStorage.
 *
 *   display  "3d" the three.js character (when the device can draw it),
 *            "2d" the SVG portrait, "hidden" no companion at all
 *   motion   "system" follows prefers-reduced-motion, "reduced" or "full" override it
 *
 * Storage can be missing or throw (private windows, blocked site data); reads
 * then return the defaults and saves still apply for this page through the
 * COMPANION_PREFS_EVENT window event.
 *
 * A build can make the 2D portrait the default with VITE_COMPANION_DISPLAY=2d
 * (or "hidden"); a saved choice still wins.
 */
import { useEffect, useState } from "react";

export type CompanionDisplay = "3d" | "2d" | "hidden";
export type CompanionMotion = "system" | "reduced" | "full";
export type CompanionPrefs = { display: CompanionDisplay; motion: CompanionMotion };

export const COMPANION_PREFS_KEY = "hannah.companion.prefs";
export const COMPANION_PREFS_EVENT = "hannah:companion-prefs";

const DISPLAYS: readonly CompanionDisplay[] = ["3d", "2d", "hidden"];
const MOTIONS: readonly CompanionMotion[] = ["system", "reduced", "full"];

type StorageLike = Pick<Storage, "getItem" | "setItem">;

function buildDefaultDisplay(): string | undefined {
  try {
    return (import.meta.env as Record<string, string | undefined>).VITE_COMPANION_DISPLAY;
  } catch {
    return undefined;
  }
}

/** The defaults, given the build's VITE_COMPANION_DISPLAY value. */
export function defaultCompanionPrefs(buildDisplay: string | undefined = buildDefaultDisplay()): CompanionPrefs {
  const display = buildDisplay?.trim().toLowerCase();
  return { display: DISPLAYS.includes(display as CompanionDisplay) ? display as CompanionDisplay : "3d", motion: "system" };
}

function storage(): StorageLike | null {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

/** Validate anything (parsed JSON, an event detail) into prefs, filling gaps from `fallback`. */
export function normalizeCompanionPrefs(value: unknown, fallback: CompanionPrefs = defaultCompanionPrefs()): CompanionPrefs {
  const input = value && typeof value === "object" ? value as Record<string, unknown> : {};
  return {
    display: DISPLAYS.includes(input.display as CompanionDisplay) ? input.display as CompanionDisplay : fallback.display,
    motion: MOTIONS.includes(input.motion as CompanionMotion) ? input.motion as CompanionMotion : fallback.motion,
  };
}

export function readCompanionPrefs(store: StorageLike | null = storage(), fallback: CompanionPrefs = defaultCompanionPrefs()): CompanionPrefs {
  try {
    const raw = store?.getItem(COMPANION_PREFS_KEY);
    return raw ? normalizeCompanionPrefs(JSON.parse(raw), fallback) : fallback;
  } catch {
    return fallback;
  }
}

/** Prefs saved while storage was unavailable; they apply until the page closes. */
let sessionPrefs: CompanionPrefs | null = null;

/**
 * Save a change and tell the page. Returns the prefs now in effect and whether
 * they were stored (false when storage is unavailable: they last for this page only).
 */
export function saveCompanionPrefs(change: Partial<CompanionPrefs>, store: StorageLike | null = storage()): { prefs: CompanionPrefs; stored: boolean } {
  const prefs = normalizeCompanionPrefs({ ...readCompanionPrefs(store, sessionPrefs ?? defaultCompanionPrefs()), ...change });
  let stored = false;
  try {
    if (store) {
      store.setItem(COMPANION_PREFS_KEY, JSON.stringify(prefs));
      stored = true;
    }
  } catch {
    stored = false;
  }
  sessionPrefs = stored ? null : prefs;
  try { window.dispatchEvent(new CustomEvent(COMPANION_PREFS_EVENT, { detail: prefs })); } catch { /* no window here */ }
  return { prefs, stored };
}

/** Current prefs, including ones that could not be stored. */
export function currentCompanionPrefs() {
  return sessionPrefs ?? readCompanionPrefs();
}

/** React: the prefs, updated when they change here, in another tab or in another window. */
export function useCompanionPrefs(): CompanionPrefs {
  const [prefs, setPrefs] = useState<CompanionPrefs>(currentCompanionPrefs);
  useEffect(() => {
    const onChange = (event: Event) => setPrefs(normalizeCompanionPrefs((event as CustomEvent).detail, currentCompanionPrefs()));
    const onStorage = (event: StorageEvent) => { if (event.key === COMPANION_PREFS_KEY) setPrefs(currentCompanionPrefs()); };
    window.addEventListener(COMPANION_PREFS_EVENT, onChange);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(COMPANION_PREFS_EVENT, onChange);
      window.removeEventListener("storage", onStorage);
    };
  }, []);
  return prefs;
}

// ---------- hiding and showing her again ----------

/** The display in use when she was last hidden, so "Show HANNAH" brings back the same one. */
export const COMPANION_LAST_SHOWN_KEY = "hannah.companion.lastShown";
let sessionLastShown: Exclude<CompanionDisplay, "hidden"> | null = null;

/**
 * The display "Show HANNAH" returns to: the one in use before she was hidden;
 * with none remembered, 3D where 3D can run here and the 2D portrait otherwise.
 */
export function displayToShow(threeDAvailable: boolean, store: StorageLike | null = storage()): Exclude<CompanionDisplay, "hidden"> {
  let last = sessionLastShown;
  try {
    const raw = store?.getItem(COMPANION_LAST_SHOWN_KEY);
    if (raw === "3d" || raw === "2d") last = raw;
  } catch { /* the session value stands */ }
  return last ?? (threeDAvailable ? "3d" : "2d");
}

/** Hide her, remembering the display she had. */
export function hideCompanion(store: StorageLike | null = storage()) {
  const current = sessionPrefs ?? readCompanionPrefs(store);
  if (current.display !== "hidden") {
    let stored = false;
    try {
      if (store) {
        store.setItem(COMPANION_LAST_SHOWN_KEY, current.display);
        stored = true;
      }
    } catch { /* kept for this page below */ }
    sessionLastShown = stored ? null : current.display;
  }
  return saveCompanionPrefs({ display: "hidden" }, store);
}

/** Show her again, as she was before she was hidden (see displayToShow). */
export function showCompanion(threeDAvailable: boolean, store: StorageLike | null = storage()) {
  return saveCompanionPrefs({ display: displayToShow(threeDAvailable, store) }, store);
}

// ---------- an explicit 3D choice (lite mode) ----------

/**
 * "1" once the user picked the 3D character in Settings → Companion. Lite mode
 * (services/performanceMode) shows the 2D portrait by default; this choice
 * overrides that default. Picking 2D or hidden clears it.
 */
export const COMPANION_3D_CHOSEN_KEY = "hannah.companion.chose3d";
let session3dChosen: boolean | null = null;

export function threeDChosenExplicitly(store: StorageLike | null = storage()): boolean {
  if (session3dChosen !== null) return session3dChosen;
  try { return store?.getItem(COMPANION_3D_CHOSEN_KEY) === "1"; } catch { return false; }
}

/** Remember (or forget) an explicit display choice made in Settings; call before saveCompanionPrefs. */
export function rememberDisplayChoice(display: CompanionDisplay, store: StorageLike | null = storage()) {
  const chose3d = display === "3d";
  try {
    if (store) {
      store.setItem(COMPANION_3D_CHOSEN_KEY, chose3d ? "1" : "0");
      session3dChosen = null;
      return;
    }
  } catch { /* kept for this page below */ }
  session3dChosen = chose3d;
}
