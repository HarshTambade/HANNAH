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
  reducedMotion: boolean;
};

export type FallbackReason = "no-webgl" | "software-renderer" | "low-memory" | "user-choice" | "model-failed";

export type CompanionDecision = { mode: CompanionMode; reasons: FallbackReason[]; reducedMotion: boolean };

/** Renderers that draw WebGL on the CPU: the 3D character would run at a few frames a second. */
const SOFTWARE_RENDERER = /swiftshader|llvmpipe|softpipe|software rasterizer|microsoft basic render/i;
/** At or below this much memory (GB) the 7 MB model, its textures and three.js don't fit comfortably. */
export const LOW_MEMORY_GB = 2;

type ProbeCanvas = { getContext(type: string): unknown };
type GlLike = {
  getExtension(name: string): unknown;
  getParameter(name: number): unknown;
};
export type ProbeEnv = {
  createCanvas?: () => ProbeCanvas | null;
  navigator?: { deviceMemory?: number } | null;
  matchMedia?: ((query: string) => { matches: boolean }) | null;
};

function defaultEnv(): ProbeEnv {
  const hasDocument = typeof document !== "undefined";
  return {
    createCanvas: hasDocument ? () => document.createElement("canvas") : undefined,
    navigator: typeof navigator !== "undefined" ? navigator as { deviceMemory?: number } : null,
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
  let reducedMotion = false;
  try { reducedMotion = Boolean(env.matchMedia?.("(prefers-reduced-motion: reduce)").matches); } catch { reducedMotion = false; }
  return {
    webgl2,
    webgl,
    renderer,
    deviceMemoryGb: typeof memory === "number" && Number.isFinite(memory) ? memory : null,
    reducedMotion,
  };
}

/** Which mode to show, and why it isn't 3D when it isn't. */
export function decideCompanionMode(probe: GpuProbe, prefs: Pick<CompanionPrefs, "display" | "motion">, modelFailed = false): CompanionDecision {
  const reducedMotion = prefs.motion === "reduced" ? true : prefs.motion === "full" ? false : probe.reducedMotion;
  const reasons: FallbackReason[] = [];
  if (!probe.webgl) reasons.push("no-webgl");
  else if (probe.renderer && SOFTWARE_RENDERER.test(probe.renderer)) reasons.push("software-renderer");
  if (probe.deviceMemoryGb !== null && probe.deviceMemoryGb <= LOW_MEMORY_GB) reasons.push("low-memory");
  if (prefs.display === "2d") reasons.push("user-choice");
  if (modelFailed) reasons.push("model-failed");
  // Reduced motion alone keeps 3D: the rig already slows down and skips the greeting.
  // In 2D it stops the CSS animation entirely.
  if (!reasons.length) return { mode: "3d", reasons, reducedMotion };
  return { mode: reducedMotion ? "static" : "2d", reasons, reducedMotion };
}

export const FALLBACK_REASON_TEXT: Record<FallbackReason, string> = {
  "no-webgl": "this device has no WebGL (3D graphics) available",
  "software-renderer": "3D graphics run in software here, which would be too slow",
  "low-memory": "this device has little memory",
  "user-choice": "you chose the 2D companion",
  "model-failed": "the 3D model could not be loaded",
};

let cached: GpuProbe | null = null;
/** probeGpu() once per page. */
export function cachedGpuProbe() {
  cached ??= probeGpu();
  return cached;
}
