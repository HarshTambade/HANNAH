/**
 * Can this device draw the 3D companion, and should it?
 *
 * probeGpu() asks the browser once (a throwaway canvas, released at once);
 * decideCompanionMode() turns that answer and the user's preferences into
 * one of three modes:
 *   "3d"     the three.js character
 *   "2d"     the SVG portrait (CompanionFallback), animated with CSS
 *   "static" the same portrait without animation
 * Both functions take their inputs as arguments so tests can use fake canvases.
 *
 * Low-end detection: navigator.deviceMemory (Chromium only) and
 * navigator.hardwareConcurrency (all browsers). A device that passes both but
 * still draws the character slowly is caught at runtime by the frame-rate
 * watchdog below (createFrameRateWatchdog), which AvatarScene uses to switch
 * to the 2D portrait.
 */
import type { CompanionPrefs } from "./companionPrefs";

export type CompanionMode = "3d" | "2d" | "static";

export type GpuProbe = {
  webgl2: boolean;
  webgl: boolean;
  /** The unmasked renderer string, when the browser shares it. */
  renderer: string | null;
  /** navigator.deviceMemory in GB (Chromium only), or null. */
  deviceMemoryGb: number | null;
  /** navigator.hardwareConcurrency (logical cores), or null. */
  cpuCores?: number | null;
  reducedMotion: boolean;
};

export type FallbackReason = "no-webgl" | "software-renderer" | "low-memory" | "few-cores" | "user-choice" | "lite-mode" | "model-failed" | "too-slow";
/** Why the 3D character stopped after it started: the model failed, or it drew too slowly here. */
export type RuntimeFailure = "model-failed" | "too-slow";

export type CompanionDecision = { mode: CompanionMode; reasons: FallbackReason[]; reducedMotion: boolean };

/** Renderers that draw WebGL on the CPU: the 3D character would run at a few frames a second. */
const SOFTWARE_RENDERER = /swiftshader|llvmpipe|softpipe|software rasterizer|microsoft basic render/i;
/** Whether a WebGL renderer string names a CPU (software) renderer. */
export function isSoftwareRenderer(renderer: string | null | undefined) {
  return Boolean(renderer && SOFTWARE_RENDERER.test(renderer));
}
/** At or below this much memory (GB) the 7 MB model, its textures and three.js don't fit comfortably. */
export const LOW_MEMORY_GB = 2;
/** At or below this many logical cores, three.js and the rest of the app compete for too little CPU. */
export const FEW_CORES = 2;

type ProbeCanvas = { getContext(type: string): unknown };
type GlLike = {
  getExtension(name: string): unknown;
  getParameter(name: number): unknown;
};
export type ProbeEnv = {
  createCanvas?: () => ProbeCanvas | null;
  navigator?: { deviceMemory?: number; hardwareConcurrency?: number } | null;
  matchMedia?: ((query: string) => { matches: boolean }) | null;
};

function defaultEnv(): ProbeEnv {
  const hasDocument = typeof document !== "undefined";
  return {
    createCanvas: hasDocument ? () => document.createElement("canvas") : undefined,
    navigator: typeof navigator !== "undefined" ? navigator as { deviceMemory?: number; hardwareConcurrency?: number } : null,
    matchMedia: typeof window !== "undefined" && typeof window.matchMedia === "function" ? (query) => window.matchMedia(query) : null,
  };
}

function rendererOf(gl: GlLike): string | null {
  try {
    const info = gl.getExtension("WEBGL_debug_renderer_info") as { UNMASKED_RENDERER_WEBGL: number } | null;
    const value = info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : null;
    return typeof value === "string" && value ? value : null;
  } catch {
    return null;
  }
}

function release(gl: GlLike) {
  try { (gl.getExtension("WEBGL_lose_context") as { loseContext?: () => void } | null)?.loseContext?.(); } catch { /* nothing to release */ }
}

export function probeGpu(env: ProbeEnv = defaultEnv()): GpuProbe {
  let webgl2 = false;
  let webgl = false;
  let renderer: string | null = null;
  const tryContext = (type: string) => {
    try {
      const canvas = env.createCanvas?.();
      const gl = canvas?.getContext(type) as GlLike | null | undefined;
      if (!gl) return false;
      renderer ??= rendererOf(gl);
      release(gl);
      return true;
    } catch {
      return false;
    }
  };
  webgl2 = tryContext("webgl2");
  webgl = webgl2 || tryContext("webgl") || tryContext("experimental-webgl");
  const memory = env.navigator?.deviceMemory;
  const cores = env.navigator?.hardwareConcurrency;
  let reducedMotion = false;
  try { reducedMotion = Boolean(env.matchMedia?.("(prefers-reduced-motion: reduce)").matches); } catch { reducedMotion = false; }
  return {
    webgl2,
    webgl,
    renderer,
    deviceMemoryGb: typeof memory === "number" && Number.isFinite(memory) ? memory : null,
    cpuCores: typeof cores === "number" && Number.isFinite(cores) && cores > 0 ? cores : null,
    reducedMotion,
  };
}

/**
 * Which mode to show, and why it isn't 3D when it isn't. `liteDefault`: the
 * app's lite performance tier is on (services/performanceMode) and the user
 * hasn't picked 3D themselves, so the 2D portrait is the default.
 */
export function decideCompanionMode(probe: GpuProbe, prefs: Pick<CompanionPrefs, "display" | "motion">, runtimeFailure: boolean | RuntimeFailure = false, liteDefault = false): CompanionDecision {
  const reducedMotion = prefs.motion === "reduced" ? true : prefs.motion === "full" ? false : probe.reducedMotion;
  const reasons: FallbackReason[] = [];
  if (!probe.webgl) reasons.push("no-webgl");
  else if (isSoftwareRenderer(probe.renderer)) reasons.push("software-renderer");
  if (probe.deviceMemoryGb !== null && probe.deviceMemoryGb <= LOW_MEMORY_GB) reasons.push("low-memory");
  if (typeof probe.cpuCores === "number" && probe.cpuCores <= FEW_CORES) reasons.push("few-cores");
  if (prefs.display === "2d") reasons.push("user-choice");
  else if (liteDefault && !reasons.length) reasons.push("lite-mode");
  if (runtimeFailure) reasons.push(runtimeFailure === "too-slow" ? "too-slow" : "model-failed");
  // Reduced motion alone keeps 3D: the rig already slows down and skips the greeting.
  // In 2D it stops the CSS animation entirely.
  if (!reasons.length) return { mode: "3d", reasons, reducedMotion };
  return { mode: reducedMotion ? "static" : "2d", reasons, reducedMotion };
}

export const FALLBACK_REASON_TEXT: Record<FallbackReason, string> = {
  "no-webgl": "this device has no WebGL (3D graphics) available",
  "software-renderer": "3D graphics run in software here, which would be too slow",
  "low-memory": "this device has little memory",
  "few-cores": "this device has only a few processor cores",
  "user-choice": "you chose the 2D companion",
  "lite-mode": "lite mode is on for this device (choose 3D in Settings → Companion to override)",
  "model-failed": "the 3D model could not be loaded",
  "too-slow": "the 3D character was drawing too slowly here",
};

/** The watchdog's limits: below MIN_FPS for WINDOWS whole windows of WINDOW_MS in a row switches to 2D. */
export const FRAME_WATCHDOG = { minFps: 20, windowMs: 5000, windows: 3, warmupMs: 4000, gapMs: 1000 } as const;

/**
 * Frame-rate watchdog for the 3D character. Feed it every frame's delta (in
 * seconds, as three.js reports it); it returns true once the character has
 * drawn below minFps for `windows` measuring windows in a row. The first
 * warmupMs (model upload, shader compile) is not measured, and a gap longer
 * than gapMs (a hidden tab, a paused window) restarts the current window
 * instead of counting as a slow frame.
 */
export function createFrameRateWatchdog(limits: { minFps: number; windowMs: number; windows: number; warmupMs: number; gapMs: number } = FRAME_WATCHDOG) {
  let warmed = 0;
  let elapsed = 0;
  let frames = 0;
  let slowWindows = 0;
  let tripped = false;
  return (deltaSeconds: number): boolean => {
    if (tripped) return true;
    const ms = deltaSeconds * 1000;
    if (!Number.isFinite(ms) || ms <= 0) return false;
    if (ms > limits.gapMs) {
      elapsed = 0;
      frames = 0;
      return false;
    }
    if (warmed < limits.warmupMs) {
      warmed += ms;
      return false;
    }
    elapsed += ms;
    frames += 1;
    if (elapsed < limits.windowMs) return false;
    const fps = (frames * 1000) / elapsed;
    slowWindows = fps < limits.minFps ? slowWindows + 1 : 0;
    elapsed = 0;
    frames = 0;
    tripped = slowWindows >= limits.windows;
    return tripped;
  };
}

let cached: GpuProbe | null = null;
/** probeGpu() once per page. */
export function cachedGpuProbe() {
  cached ??= probeGpu();
  return cached;
}

/** Whether 3D could run on this device at all, whatever the user picked (shared by "Show HANNAH" and CompanionSettings). */
export function threeDAvailableHere(probe: GpuProbe = cachedGpuProbe()) {
  return decideCompanionMode(probe, { display: "3d", motion: "system" }).mode === "3d";
}
