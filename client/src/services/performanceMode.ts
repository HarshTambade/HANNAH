/**
 * App-wide performance tier: "full" (glass blur, 3D companion, every
 * animation) or "lite" (for 2–4 GB phones and old laptops with weak or
 * software graphics).
 *
 *   setting  "auto" (default) picks the tier from the device, "lite" or "full" force it
 *   tier     what is in effect; applied as <html data-perf="lite|full"> so CSS
 *            (index.css, html[data-perf="lite"]) can drop the expensive effects
 *
 * Auto chooses lite when any of these hold:
 *   - navigator.deviceMemory ≤ 4 GB (when the browser reports it)
 *   - navigator.hardwareConcurrency ≤ 4 logical cores
 *   - no WebGL, or WebGL drawn in software (SwiftShader, llvmpipe, Microsoft Basic Render…)
 *   - the browser asks to save data (navigator.connection.saveData)
 *   - the 3D companion's frame-rate watchdog tripped here before (remembered)
 *
 * The GPU facts come from the companion's probe (avatar/gpuSupport), probed
 * once per page and shared with it. decidePerformanceTier() is pure so tests
 * can feed it any device.
 */
import { useEffect, useState } from "react";
import { cachedGpuProbe, isSoftwareRenderer, type GpuProbe } from "./avatar/gpuSupport";

export type PerformanceSetting = "auto" | "lite" | "full";
export type PerformanceTier = "lite" | "full";
export type LiteReason = "low-memory" | "few-cores" | "no-webgl" | "software-renderer" | "save-data" | "slow-frames";

export type PerformanceSignals = {
  deviceMemoryGb: number | null;
  cpuCores: number | null;
  webgl: boolean;
  renderer: string | null;
  saveData: boolean;
  slowFramesSeen: boolean;
};

export type PerformanceDecision = {
  setting: PerformanceSetting;
  tier: PerformanceTier;
  /** What auto would choose here, and why (shown in Settings whatever the setting). */
  autoTier: PerformanceTier;
  reasons: LiteReason[];
};

export const PERFORMANCE_SETTING_KEY = "hannah.perf.mode";
export const SLOW_FRAMES_KEY = "hannah.perf.slowFrames";
/** The tier last applied here; public/boot.js applies it before the first paint of the next start. */
export const LAST_TIER_KEY = "hannah.perf.tier";
export const PERFORMANCE_EVENT = "hannah:perf-mode";
/** At or below this much memory (GB) auto picks lite. */
export const LITE_MEMORY_GB = 4;
/** At or below this many logical cores auto picks lite. */
export const LITE_CORES = 4;

const SETTINGS: readonly PerformanceSetting[] = ["auto", "lite", "full"];

export const LITE_REASON_TEXT: Record<LiteReason, string> = {
  "low-memory": "this device has 4 GB of memory or less",
  "few-cores": "this device has 4 processor cores or fewer",
  "no-webgl": "this device has no 3D graphics (WebGL)",
  "software-renderer": "graphics are drawn in software here",
  "save-data": "your browser asks to save data",
  "slow-frames": "the 3D companion drew too slowly here before",
};

/** The tier for a setting on a device with these signals. */
export function decidePerformanceTier(setting: PerformanceSetting, signals: PerformanceSignals): PerformanceDecision {
  const reasons: LiteReason[] = [];
  if (signals.deviceMemoryGb !== null && signals.deviceMemoryGb <= LITE_MEMORY_GB) reasons.push("low-memory");
  if (signals.cpuCores !== null && signals.cpuCores <= LITE_CORES) reasons.push("few-cores");
  if (!signals.webgl) reasons.push("no-webgl");
  else if (isSoftwareRenderer(signals.renderer)) reasons.push("software-renderer");
  if (signals.saveData) reasons.push("save-data");
  if (signals.slowFramesSeen) reasons.push("slow-frames");
  const autoTier: PerformanceTier = reasons.length ? "lite" : "full";
  return { setting, tier: setting === "auto" ? autoTier : setting, autoTier, reasons };
}

type StorageLike = Pick<Storage, "getItem" | "setItem">;

function storage(): StorageLike | null {
  try {
    return typeof localStorage !== "undefined" ? localStorage : null;
  } catch {
    return null;
  }
}

/** Set when storage is unavailable, so a choice still lasts for this page. */
let sessionSetting: PerformanceSetting | null = null;
let sessionSlowFrames = false;

export function readPerformanceSetting(store: StorageLike | null = storage()): PerformanceSetting {
  if (sessionSetting) return sessionSetting;
  try {
    const raw = store?.getItem(PERFORMANCE_SETTING_KEY);
    return SETTINGS.includes(raw as PerformanceSetting) ? raw as PerformanceSetting : "auto";
  } catch {
    return "auto";
  }
}

function slowFramesSeen(store: StorageLike | null = storage()) {
  if (sessionSlowFrames) return true;
  try { return store?.getItem(SLOW_FRAMES_KEY) === "1"; } catch { return false; }
}

/** The device's signals: the shared GPU probe plus the browser's data-saver and the remembered watchdog trip. */
export function readPerformanceSignals(probe: Pick<GpuProbe, "webgl" | "renderer" | "deviceMemoryGb" | "cpuCores"> = cachedGpuProbe(), store: StorageLike | null = storage()): PerformanceSignals {
  let saveData = false;
  try {
    saveData = Boolean((typeof navigator !== "undefined" ? (navigator as { connection?: { saveData?: boolean } }).connection : undefined)?.saveData);
  } catch { saveData = false; }
  return {
    deviceMemoryGb: probe.deviceMemoryGb,
    cpuCores: probe.cpuCores ?? null,
    webgl: probe.webgl,
    renderer: probe.renderer,
    saveData,
    slowFramesSeen: slowFramesSeen(store),
  };
}

export function currentPerformance(): PerformanceDecision {
  return decidePerformanceTier(readPerformanceSetting(), readPerformanceSignals());
}

/** Put the tier on <html data-perf>, where index.css reads it, and remember it for the next start. Returns the decision. */
export function applyPerformanceTier(decision: PerformanceDecision = currentPerformance(), store: StorageLike | null = storage()): PerformanceDecision {
  try {
    if (typeof document !== "undefined") document.documentElement.dataset.perf = decision.tier;
  } catch { /* no document here */ }
  try {
    if (store?.getItem(LAST_TIER_KEY) !== decision.tier) store?.setItem(LAST_TIER_KEY, decision.tier);
  } catch { /* the next start decides again */ }
  return decision;
}

function announce() {
  const decision = applyPerformanceTier();
  try { window.dispatchEvent(new CustomEvent(PERFORMANCE_EVENT, { detail: decision })); } catch { /* no window here */ }
  return decision;
}

/** Save the setting, apply it and tell the page. `stored` is false when it lasts for this page only. */
export function savePerformanceSetting(setting: PerformanceSetting, store: StorageLike | null = storage()): { decision: PerformanceDecision; stored: boolean } {
  let stored = false;
  try {
    if (store) {
      store.setItem(PERFORMANCE_SETTING_KEY, setting);
      stored = true;
    }
  } catch { stored = false; }
  sessionSetting = stored ? null : setting;
  return { decision: announce(), stored };
}

/** The 3D companion's frame-rate watchdog tripped: remember it, so auto picks lite from now on. */
export function rememberSlowFrames(store: StorageLike | null = storage()) {
  if (slowFramesSeen(store)) return;
  try { store?.setItem(SLOW_FRAMES_KEY, "1"); } catch { /* kept for this page below */ }
  sessionSlowFrames = true;
  announce();
}

/** React: the performance decision, updated when the setting changes here or in another window. */
export function usePerformanceMode(): PerformanceDecision {
  const [decision, setDecision] = useState<PerformanceDecision>(currentPerformance);
  useEffect(() => {
    const update = () => setDecision(currentPerformance());
    const onStorage = (event: StorageEvent) => {
      if (event.key === PERFORMANCE_SETTING_KEY || event.key === SLOW_FRAMES_KEY) setDecision(applyPerformanceTier());
    };
    window.addEventListener(PERFORMANCE_EVENT, update);
    window.addEventListener("storage", onStorage);
    return () => {
      window.removeEventListener(PERFORMANCE_EVENT, update);
      window.removeEventListener("storage", onStorage);
    };
  }, []);
  return decision;
}

/** React: true when the lite tier is in effect. */
export function useLiteMode(): boolean {
  return usePerformanceMode().tier === "lite";
}

/** Non-React code (polls, timers): is lite in effect right now? Reads the attribute applied above. */
export function liteModeActive(): boolean {
  try {
    return typeof document !== "undefined" && document.documentElement.dataset.perf === "lite";
  } catch {
    return false;
  }
}
