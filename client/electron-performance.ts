// Older and low-end PCs (mostly Windows): when the desktop app turns GPU
// acceleration off, and when non-urgent startup work runs. Pure functions with
// no Electron import, so node --test can run them (electron-performance.test.mjs);
// electron-main.ts applies them. Copied to client/electron/ by
// scripts/prepare-electron-release.mjs.

/** Kept in the app's data folder after the GPU process crashed. */
export const GPU_FALLBACK_FILE = "gpu-fallback.json";

export type GpuFallbackRecord = { version: string; reason: string; at: number };

export type GpuDecision =
  | { disable: false; why: null; forgetRecord: boolean }
  | { disable: true; why: "env" | "flag" | "crash"; forgetRecord: boolean };

/** A child process that is gone, as Electron's `child-process-gone` describes it. */
export type ChildProcessGone = { type: string; reason: string; exitCode?: number };

/**
 * Whether a vanished child process means the graphics driver can't be trusted:
 * the GPU process, gone for any reason but a clean exit or being killed from
 * outside (Task Manager, shutdown), which says nothing about the driver.
 */
export function isGpuCrash(details: ChildProcessGone): boolean {
  return details.type === "GPU" && details.reason !== "clean-exit" && details.reason !== "killed";
}

export function gpuFallbackRecord(details: ChildProcessGone, version: string, now = Date.now()): GpuFallbackRecord {
  return { version, reason: details.reason, at: now };
}

/** A saved record, or null when there is none or it isn't one. */
export function parseGpuFallbackRecord(value: unknown): GpuFallbackRecord | null {
  if (!value || typeof value !== "object") return null;
  const record = value as Partial<GpuFallbackRecord>;
  if (typeof record.version !== "string" || !record.version) return null;
  return { version: record.version, reason: typeof record.reason === "string" ? record.reason : "unknown", at: Number(record.at) || 0 };
}

/**
 * Turn GPU acceleration off for this launch?
 *  - HANNAH_DISABLE_GPU=1 (or "true") in the environment, or --disable-gpu on the command line: yes.
 *  - The GPU process crashed in an earlier run of this same version: yes. The record
 *    holds until the app version changes; a new version (often a new Electron and
 *    Chromium, with its own GPU blocklist) gets a fresh try, so the record is forgotten.
 */
export function decideHardwareAcceleration(input: { argv: readonly string[]; env: Record<string, string | undefined>; record: unknown; version: string }): GpuDecision {
  const record = parseGpuFallbackRecord(input.record);
  const forgetRecord = input.record != null && (!record || record.version !== input.version);
  const envValue = String(input.env.HANNAH_DISABLE_GPU ?? "").trim().toLowerCase();
  if (envValue === "1" || envValue === "true") return { disable: true, why: "env", forgetRecord };
  if (input.argv.includes("--disable-gpu")) return { disable: true, why: "flag", forgetRecord };
  if (record && record.version === input.version) return { disable: true, why: "crash", forgetRecord: false };
  return { disable: false, why: null, forgetRecord };
}

/**
 * Runs `task` once, `delayMs` after `loaded()` is first called (the app page has
 * loaded), so it doesn't compete with first paint on a slow disk or CPU; or after
 * `fallbackMs` if the page never loads, so the work (an update check, which could
 * be the fix for a page that won't load) still happens.
 */
export function deferUntilLoaded(task: () => void, options: {
  delayMs: number;
  fallbackMs: number;
  setTimer?: (callback: () => void, ms: number) => unknown;
  clearTimer?: (handle: unknown) => void;
}) {
  const setTimer = options.setTimer ?? ((callback: () => void, ms: number) => {
    const handle = setTimeout(callback, ms);
    (handle as { unref?: () => void }).unref?.();
    return handle;
  });
  const clearTimer = options.clearTimer ?? ((handle: unknown) => clearTimeout(handle as ReturnType<typeof setTimeout>));
  let done = false;
  let scheduled = false;
  const run = () => {
    if (done) return;
    done = true;
    clearTimer(fallback);
    task();
  };
  const fallback = setTimer(run, options.fallbackMs);
  return {
    loaded() {
      if (done || scheduled) return;
      scheduled = true;
      setTimer(run, options.delayMs);
    },
  };
}
