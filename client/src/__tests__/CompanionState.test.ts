import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import {
  COMPANION_STATES, CompanionStateMachine, DEFAULT_SIGNALS, FALL_DELAY_MS, readReportedSignals, resolveCompanionState,
  signalsFromActivity, SLEEP_AFTER_MS, type CompanionSignals,
} from "../services/avatar/companionState";
import { createFrameRateWatchdog, decideCompanionMode, FRAME_WATCHDOG, probeGpu, type GpuProbe, type ProbeEnv } from "../services/avatar/gpuSupport";
import {
  COMPANION_LAST_SHOWN_KEY, COMPANION_PREFS_EVENT, COMPANION_PREFS_KEY, defaultCompanionPrefs, displayToShow, hideCompanion, normalizeCompanionPrefs,
  readCompanionPrefs, saveCompanionPrefs, showCompanion,
} from "../services/avatar/companionPrefs";
import {
  clampCompanionBounds, defaultCompanionBounds, DESKTOP_HIDE_PATTERN, desktopHideHash, desktopWindowHandles, nextCompanionView, readCompanionMessage, readCompanionView, restoreCompanionBounds,
  saveCompanionView, shareableSignals, signalsFromShared,
} from "../services/companionWindow";
import { ACTIVITY_LAYERS, targetPose } from "../services/avatar/expressions";
import CompanionFallback from "../components/CompanionFallback";
import { CompanionSettingsSection } from "../components/CompanionSettings";

const signals = (change: Partial<CompanionSignals> = {}): CompanionSignals => ({ ...DEFAULT_SIGNALS, ...change });

describe("companion state priorities", () => {
  it("maps each app situation to its state", () => {
    expect(resolveCompanionState(signals())).toBe("idle");
    expect(resolveCompanionState(signals({ listening: true }))).toBe("listening");
    expect(resolveCompanionState(signals({ thinking: true }))).toBe("thinking");
    expect(resolveCompanionState(signals({ speaking: true }))).toBe("speaking");
    expect(resolveCompanionState(signals({ speaking: true, explaining: true }))).toBe("explaining");
    expect(resolveCompanionState(signals({ agentTaskRunning: true }))).toBe("working");
    expect(resolveCompanionState(signals({ waitingApproval: true }))).toBe("warning");
    expect(resolveCompanionState(signals({ error: true }))).toBe("warning");
    expect(resolveCompanionState(signals({ emotion: "happy" }))).toBe("happy");
    expect(resolveCompanionState(signals({ emotion: "surprised" }))).toBe("happy");
    expect(resolveCompanionState(signals({ emotion: "sad" }))).toBe("concerned");
    expect(resolveCompanionState(signals({ emotion: "angry" }))).toBe("concerned");
    expect(resolveCompanionState(signals({ idleMs: SLEEP_AFTER_MS }))).toBe("sleeping");
    expect(resolveCompanionState(signals({ windowHidden: true }))).toBe("sleeping");
  });

  it("orders them: hidden > warning > listening > explaining > speaking > thinking > working > asleep > emotion", () => {
    const all = signals({ listening: true, thinking: true, speaking: true, explaining: true, agentTaskRunning: true, waitingApproval: true, emotion: "happy", idleMs: SLEEP_AFTER_MS });
    expect(resolveCompanionState({ ...all, windowHidden: true })).toBe("sleeping");
    expect(resolveCompanionState(all)).toBe("warning");
    expect(resolveCompanionState({ ...all, waitingApproval: false })).toBe("listening");
    expect(resolveCompanionState({ ...all, waitingApproval: false, listening: false })).toBe("explaining");
    expect(resolveCompanionState({ ...all, waitingApproval: false, listening: false, explaining: false })).toBe("speaking");
    expect(resolveCompanionState({ ...all, waitingApproval: false, listening: false, explaining: false, speaking: false })).toBe("thinking");
    expect(resolveCompanionState(signals({ agentTaskRunning: true, idleMs: SLEEP_AFTER_MS }))).toBe("working");
    expect(resolveCompanionState(signals({ emotion: "happy", idleMs: SLEEP_AFTER_MS }))).toBe("sleeping");
  });

  it("covers all ten states", () => {
    expect(COMPANION_STATES).toHaveLength(10);
    expect([...COMPANION_STATES].sort()).toEqual(["concerned", "explaining", "happy", "idle", "listening", "sleeping", "speaking", "thinking", "warning", "working"]);
  });

  it("turns chat activity and reported signals into signals, ignoring anything unknown", () => {
    expect(signalsFromActivity("speaking")).toEqual({ listening: false, thinking: false, speaking: true });
    expect(readReportedSignals({ agentTaskRunning: true, error: "yes", root: true })).toEqual({ agentTaskRunning: true });
    expect(readReportedSignals(null)).toEqual({});
  });
});

describe("companion state debounce", () => {
  it("rises to a higher priority at once", () => {
    const machine = new CompanionStateMachine();
    expect(machine.update(signals({ thinking: true }), 0).state).toBe("thinking");
    expect(machine.update(signals({ speaking: true }), 10).state).toBe("speaking");
    expect(machine.update(signals({ error: true }), 20).state).toBe("warning");
  });

  it("holds a lower priority back until it has lasted FALL_DELAY_MS", () => {
    const machine = new CompanionStateMachine();
    machine.update(signals({ speaking: true }), 0);
    const step = machine.update(signals({ thinking: true }), 1000);
    expect(step.state).toBe("speaking");
    expect(step.recheckInMs).toBe(FALL_DELAY_MS);
    expect(machine.update(signals({ thinking: true }), 1000 + FALL_DELAY_MS - 1).state).toBe("speaking");
    expect(machine.update(signals({ thinking: true }), 1000 + FALL_DELAY_MS).state).toBe("thinking");
  });

  it("doesn't flicker through short gaps between sentences", () => {
    const machine = new CompanionStateMachine();
    const seen = new Set<string>();
    for (let t = 0; t < 5000; t += 100) {
      // Speech with a 300 ms gap every second.
      const speaking = t % 1000 < 700;
      seen.add(machine.update(signals({ speaking }), t).state);
    }
    expect([...seen]).toEqual(["speaking"]);
  });

  it("restarts the wait when the wanted state changes", () => {
    const machine = new CompanionStateMachine();
    machine.update(signals({ speaking: true }), 0);
    machine.update(signals({ thinking: true }), 100);
    machine.update(signals({ agentTaskRunning: true }), 600);
    expect(machine.update(signals({ agentTaskRunning: true }), 100 + FALL_DELAY_MS + 1).state).toBe("speaking");
    expect(machine.update(signals({ agentTaskRunning: true }), 600 + FALL_DELAY_MS).state).toBe("working");
  });

  it("says when to look again for falling asleep", () => {
    const machine = new CompanionStateMachine();
    const step = machine.update(signals({ idleMs: SLEEP_AFTER_MS - 1000 }), 0);
    expect(step).toEqual({ state: "idle", recheckInMs: 1000 });
    // Sleep outranks idle, and the five idle minutes are already its debounce.
    expect(machine.update(signals({ idleMs: SLEEP_AFTER_MS }), 1000)).toEqual({ state: "sleeping", recheckInMs: null });
    // Any touch: she wakes after the short delay (idle is lower priority than sleeping).
    expect(machine.update(signals({ idleMs: 0 }), 2000).state).toBe("sleeping");
    expect(machine.update(signals({ idleMs: FALL_DELAY_MS }), 2000 + FALL_DELAY_MS).state).toBe("idle");
    machine.update(signals({ idleMs: SLEEP_AFTER_MS }), 3000);
    // Spoken to: she wakes at once.
    expect(machine.update(signals({ listening: true }), 5000).state).toBe("listening");
  });

  it("counts idle time from the end of her last activity, not only the last touch", () => {
    const machine = new CompanionStateMachine();
    // A ten-minute voice conversation without a click.
    machine.update(signals({ speaking: true, idleMs: 0 }), 0);
    expect(machine.update(signals({ speaking: true, idleMs: 600_000 }), 600_000).state).toBe("speaking");
    const after = machine.update(signals({ idleMs: 600_100 }), 600_100);
    expect(after.state).toBe("speaking");
    expect(machine.update(signals({ idleMs: 601_000 }), 601_000).state).toBe("idle");
    expect(machine.update(signals({ idleMs: 600_000 + SLEEP_AFTER_MS - 1 }), 600_000 + SLEEP_AFTER_MS - 1).state).toBe("idle");
    expect(machine.update(signals({ idleMs: 600_100 + SLEEP_AFTER_MS }), 600_100 + SLEEP_AFTER_MS).state).toBe("sleeping");
  });

  it("sleeps at once when her window is hidden, and wakes after the delay", () => {
    const machine = new CompanionStateMachine();
    machine.update(signals({ speaking: true }), 0);
    expect(machine.update(signals({ speaking: true, windowHidden: true }), 10).state).toBe("sleeping");
    expect(machine.update(signals({ speaking: true }), 20).state).toBe("sleeping");
    expect(machine.update(signals({ speaking: true }), 20 + FALL_DELAY_MS).state).toBe("speaking");
  });
});

describe("companion poses", () => {
  it("has a layer for every state, using only the existing channels", () => {
    for (const state of COMPANION_STATES) {
      expect(ACTIVITY_LAYERS[state], state).toBeDefined();
      const pose = targetPose("neutral", state);
      for (const value of Object.values(pose)) expect(Number.isFinite(value)).toBe(true);
      expect(Object.keys(pose).sort()).toEqual(Object.keys(targetPose("neutral", "idle")).sort());
    }
  });

  it("gives the new states distinct poses", () => {
    const idle = targetPose("neutral", "idle");
    expect(targetPose("neutral", "sleeping")["face.lid"]).toBeGreaterThanOrEqual(1);
    expect(targetPose("neutral", "sleeping")["head.x"]).toBeGreaterThan(idle["head.x"] + 0.2);
    expect(targetPose("neutral", "concerned")["face.frown"]).toBeGreaterThan(0.3);
    expect(targetPose("neutral", "happy")["face.smile"]).toBeGreaterThan(idle["face.smile"]);
    expect(targetPose("neutral", "warning")["face.browUp"]).toBeGreaterThan(0.5);
    expect(targetPose("neutral", "working")["eyes.x"]).toBeGreaterThan(0.2);
    expect(Math.abs(targetPose("neutral", "explaining")["lowerArmA.x"])).toBeGreaterThan(0.5);
  });
});

const probe = (change: Partial<GpuProbe> = {}): GpuProbe => ({ webgl2: true, webgl: true, renderer: "ANGLE (Apple, Apple M2, OpenGL 4.1)", deviceMemoryGb: 8, reducedMotion: false, ...change });
const systemPrefs = { display: "3d" as const, motion: "system" as const };

/** A fake canvas whose contexts answer like a browser would. */
function fakeEnv({ contexts = ["webgl2", "webgl"], renderer = "ANGLE (NVIDIA GeForce RTX 3060)", memory, reduced = false, throws = false }: {
  contexts?: string[]; renderer?: string | null; memory?: number; reduced?: boolean; throws?: boolean;
} = {}) {
  const lost = vi.fn();
  const env: ProbeEnv = {
    createCanvas: () => ({
      getContext(type: string) {
        if (throws) throw new Error("context creation failed");
        if (!contexts.includes(type)) return null;
        return {
          getExtension(name: string) {
            if (name === "WEBGL_debug_renderer_info") return renderer === null ? null : { UNMASKED_RENDERER_WEBGL: 0x9246 };
            if (name === "WEBGL_lose_context") return { loseContext: lost };
            return null;
          },
          getParameter: (name: number) => (name === 0x9246 ? renderer : null),
        };
      },
    }),
    navigator: memory === undefined ? {} : { deviceMemory: memory },
    matchMedia: () => ({ matches: reduced }),
  };
  return { env, lost };
}

describe("gpu support", () => {
  it("probes WebGL2, the renderer, memory and reduced motion, and releases the test context", () => {
    const { env, lost } = fakeEnv({ memory: 4, reduced: true });
    expect(probeGpu(env)).toEqual({ webgl2: true, webgl: true, renderer: "ANGLE (NVIDIA GeForce RTX 3060)", deviceMemoryGb: 4, cpuCores: null, reducedMotion: true });
    expect(lost).toHaveBeenCalled();
  });

  it("falls back to WebGL 1 and copes with no WebGL, a hidden renderer or a throwing canvas", () => {
    expect(probeGpu(fakeEnv({ contexts: ["webgl"] }).env)).toMatchObject({ webgl2: false, webgl: true });
    expect(probeGpu(fakeEnv({ contexts: [] }).env)).toMatchObject({ webgl2: false, webgl: false, renderer: null });
    expect(probeGpu(fakeEnv({ renderer: null }).env)).toMatchObject({ webgl: true, renderer: null });
    expect(probeGpu(fakeEnv({ throws: true }).env)).toMatchObject({ webgl: false });
    expect(probeGpu({}).webgl).toBe(false);
  });

  it("chooses 3D on a real GPU, 2D without one or on a software renderer or little memory", () => {
    expect(decideCompanionMode(probe(), systemPrefs)).toEqual({ mode: "3d", reasons: [], reducedMotion: false });
    expect(decideCompanionMode(probe({ webgl: false, webgl2: false }), systemPrefs)).toMatchObject({ mode: "2d", reasons: ["no-webgl"] });
    expect(decideCompanionMode(probe({ renderer: "Google SwiftShader" }), systemPrefs).reasons).toEqual(["software-renderer"]);
    expect(decideCompanionMode(probe({ renderer: "llvmpipe (LLVM 15.0.7, 256 bits)" }), systemPrefs).mode).toBe("2d");
    expect(decideCompanionMode(probe({ deviceMemoryGb: 2 }), systemPrefs).reasons).toEqual(["low-memory"]);
    expect(decideCompanionMode(probe({ deviceMemoryGb: null }), systemPrefs).mode).toBe("3d");
    expect(decideCompanionMode(probe(), systemPrefs, true)).toMatchObject({ mode: "2d", reasons: ["model-failed"] });
    expect(decideCompanionMode(probe(), systemPrefs, "too-slow")).toMatchObject({ mode: "2d", reasons: ["too-slow"] });
  });

  it("treats two or fewer processor cores as low-end, in every browser", () => {
    const env = { ...fakeEnv().env, navigator: { hardwareConcurrency: 2 } };
    expect(probeGpu(env)).toMatchObject({ cpuCores: 2, deviceMemoryGb: null });
    expect(decideCompanionMode(probe({ cpuCores: 2, deviceMemoryGb: null }), systemPrefs)).toMatchObject({ mode: "2d", reasons: ["few-cores"] });
    expect(decideCompanionMode(probe({ cpuCores: 4 }), systemPrefs).mode).toBe("3d");
    expect(decideCompanionMode(probe({ cpuCores: null }), systemPrefs).mode).toBe("3d");
  });

  it("trips the frame-rate watchdog only after sustained slow drawing", () => {
    const run = (fps: number, seconds: number, check = createFrameRateWatchdog()) => {
      let tripped = false;
      for (let elapsed = 0; elapsed < seconds; elapsed += 1 / fps) tripped = check(1 / fps) || tripped;
      return { tripped, check };
    };
    // Smooth drawing never trips it.
    expect(run(60, 60).tripped).toBe(false);
    // 10 fps: warm-up plus three 5-second windows.
    const limit = (FRAME_WATCHDOG.warmupMs + FRAME_WATCHDOG.windowMs * FRAME_WATCHDOG.windows) / 1000;
    expect(run(10, limit - 3).tripped).toBe(false);
    expect(run(10, limit + 1).tripped).toBe(true);
    // A fast window in between resets the count.
    const { check } = run(10, (FRAME_WATCHDOG.warmupMs + FRAME_WATCHDOG.windowMs * 2) / 1000 + 0.5);
    expect(run(60, 6, check).tripped).toBe(false);
    expect(run(10, 10.5, check).tripped).toBe(false);
    // A paused window (one long gap) is not a slow frame.
    const paused = createFrameRateWatchdog();
    for (let i = 0; i < 40; i += 1) expect(paused(5)).toBe(false);
  });

  it("keeps 3D for reduced motion alone, but makes the fallback static", () => {
    expect(decideCompanionMode(probe({ reducedMotion: true }), systemPrefs)).toEqual({ mode: "3d", reasons: [], reducedMotion: true });
    expect(decideCompanionMode(probe({ webgl: false, reducedMotion: true }), systemPrefs).mode).toBe("static");
  });

  it("follows the user's display and motion choices", () => {
    expect(decideCompanionMode(probe(), { display: "2d", motion: "system" })).toMatchObject({ mode: "2d", reasons: ["user-choice"] });
    expect(decideCompanionMode(probe(), { display: "2d", motion: "reduced" }).mode).toBe("static");
    expect(decideCompanionMode(probe({ reducedMotion: true }), { display: "3d", motion: "full" }).reducedMotion).toBe(false);
    expect(decideCompanionMode(probe(), { display: "3d", motion: "reduced" }).reducedMotion).toBe(true);
  });
});

function memoryStorage(initial: Record<string, string> = {}) {
  const data = new Map(Object.entries(initial));
  return { getItem: (key: string) => data.get(key) ?? null, setItem: (key: string, value: string) => { data.set(key, value); }, data };
}
const brokenStorage = {
  getItem: () => { throw new Error("SecurityError"); },
  setItem: () => { throw new Error("QuotaExceededError"); },
};

describe("companion prefs", () => {
  it("defaults to 3D following the system, or to the build's VITE_COMPANION_DISPLAY", () => {
    expect(defaultCompanionPrefs(undefined)).toEqual({ display: "3d", motion: "system" });
    expect(defaultCompanionPrefs("2d")).toEqual({ display: "2d", motion: "system" });
    expect(defaultCompanionPrefs(" Hidden ")).toEqual({ display: "hidden", motion: "system" });
    expect(defaultCompanionPrefs("4d")).toEqual({ display: "3d", motion: "system" });
  });

  it("saves and reads back, validating what it finds", () => {
    const store = memoryStorage();
    const { prefs, stored } = saveCompanionPrefs({ display: "2d" }, store);
    expect(stored).toBe(true);
    expect(prefs).toEqual({ display: "2d", motion: "system" });
    expect(readCompanionPrefs(store)).toEqual({ display: "2d", motion: "system" });
    saveCompanionPrefs({ motion: "reduced" }, store);
    expect(readCompanionPrefs(store)).toEqual({ display: "2d", motion: "reduced" });
    expect(readCompanionPrefs(memoryStorage({ [COMPANION_PREFS_KEY]: "{not json" }))).toEqual(defaultCompanionPrefs());
    expect(readCompanionPrefs(memoryStorage({ [COMPANION_PREFS_KEY]: JSON.stringify({ display: "4d", motion: "full" }) }))).toEqual({ display: defaultCompanionPrefs().display, motion: "full" });
    expect(normalizeCompanionPrefs("nope", { display: "2d", motion: "full" })).toEqual({ display: "2d", motion: "full" });
  });

  it("survives storage that throws and still tells the page", () => {
    const target = new EventTarget();
    vi.stubGlobal("window", target);
    const heard: unknown[] = [];
    target.addEventListener(COMPANION_PREFS_EVENT, (event) => heard.push((event as CustomEvent).detail));
    expect(readCompanionPrefs(brokenStorage)).toEqual(defaultCompanionPrefs());
    const result = saveCompanionPrefs({ display: "hidden" }, brokenStorage);
    expect(result).toEqual({ prefs: { display: "hidden", motion: "system" }, stored: false });
    expect(heard).toEqual([{ display: "hidden", motion: "system" }]);
    expect(readCompanionPrefs(null)).toEqual(defaultCompanionPrefs());
  });
});

describe("hiding and showing the companion", () => {
  it("brings back the display she had before she was hidden", () => {
    vi.stubGlobal("window", new EventTarget());
    const store = memoryStorage();
    saveCompanionPrefs({ display: "2d" }, store);
    hideCompanion(store);
    expect(readCompanionPrefs(store).display).toBe("hidden");
    expect(store.data.get(COMPANION_LAST_SHOWN_KEY)).toBe("2d");
    // 3D could run here, but she was 2D: she comes back 2D.
    expect(showCompanion(true, store).prefs.display).toBe("2d");
  });

  it("with nothing remembered, shows 3D only where 3D can run", () => {
    expect(displayToShow(true, memoryStorage())).toBe("3d");
    expect(displayToShow(false, memoryStorage())).toBe("2d");
    expect(displayToShow(false, memoryStorage({ [COMPANION_LAST_SHOWN_KEY]: "3d" }))).toBe("3d");
  });
});

describe("companion settings", () => {
  it("renders the display and motion choices, and the honest list of live states", () => {
    const html = renderToStaticMarkup(createElement(CompanionSettingsSection));
    expect(html).toContain('id="companion-settings"');
    for (const value of ["3d", "2d", "hidden"]) expect(html).toMatch(new RegExp(`<input type="radio"[^>]*name="companion-display"[^>]*value="${value}"`));
    for (const value of ["system", "reduced", "full"]) expect(html).toMatch(new RegExp(`<input type="radio"[^>]*name="companion-motion"[^>]*value="${value}"`));
    // No WebGL in this test environment: 3D is shown as unavailable, not offered.
    expect(html).toMatch(/<input type="radio" disabled=""[^>]*value="3d"/);
    expect(html).toContain("Unavailable:");
    expect(html).toContain("Hide HANNAH");
    expect(html).toContain("works while the agent acts");
    expect(html).toContain("Explaining is built but not");
  });

  it("is mounted on the settings screen", () => {
    const app = readFileSync(resolve(__dirname, "../App.tsx"), "utf8");
    const settings = app.slice(app.indexOf('if (screen === "settings")'));
    expect(settings.slice(0, settings.indexOf("</AppShell>"))).toContain("<CompanionSettingsSection />");
  });
});

describe("companion scene module", () => {
  it("probes the GPU and preloads the model only when a scene mounts, not on import", () => {
    // The page-level module (AvatarScene) and the three.js stage it loads on demand (Avatar3DStage).
    for (const file of ["../components/AvatarScene.tsx", "../components/Avatar3DStage.tsx"]) {
      const source = readFileSync(resolve(__dirname, file), "utf8");
      const topLevel = source.split("\n").filter((line) => /^(if|useGLTF|cachedGpuProbe|const \w+ = cachedGpuProbe)/.test(line));
      expect(topLevel).toEqual([]);
    }
    const stage = readFileSync(resolve(__dirname, "../components/Avatar3DStage.tsx"), "utf8");
    expect(stage).toMatch(/useEffect\(\(\) => \{ preloadAvatarModel\(\); \}, \[\]\)/);
  });
});

describe("companion window", () => {
  const area = { x: 0, y: 25, width: 1440, height: 875 };

  it("opens bottom right of the work area by default", () => {
    expect(defaultCompanionBounds(area)).toEqual({ x: 1440 - 280 - 24, y: 25 + 875 - 360 - 24, width: 280, height: 360 });
  });

  it("keeps the window on screen and within its size limits", () => {
    expect(clampCompanionBounds({ x: 5000, y: -300, width: 300, height: 400 }, area)).toEqual({ x: 1140, y: 25, width: 300, height: 400 });
    expect(clampCompanionBounds({ x: -50, y: 2000, width: 10, height: 10 }, area)).toEqual({ x: 0, y: 25 + 875 - 200, width: 160, height: 200 });
    expect(clampCompanionBounds({ x: 10, y: 30, width: 5000, height: 5000 }, area)).toEqual({ x: 10, y: 25, width: 720, height: 875 });
    // A second display to the left, at negative coordinates.
    expect(clampCompanionBounds({ x: -1000, y: 100, width: 280, height: 360 }, { x: -1920, y: 0, width: 1920, height: 1050 })).toEqual({ x: -1000, y: 100, width: 280, height: 360 });
    // A tiny work area: never wider than it.
    expect(clampCompanionBounds({ x: 0, y: 0, width: 400, height: 400 }, { x: 0, y: 0, width: 150, height: 150 })).toEqual({ x: 0, y: 0, width: 160, height: 200 });
  });

  it("restores saved bounds only when they are usable", () => {
    expect(restoreCompanionBounds({ x: 100, y: 100, width: 300, height: 380 }, area)).toEqual({ x: 100, y: 100, width: 300, height: 380 });
    expect(restoreCompanionBounds({ x: "100", y: 100, width: 300, height: 380 }, area)).toEqual(defaultCompanionBounds(area));
    expect(restoreCompanionBounds(null, area)).toEqual(defaultCompanionBounds(area));
    expect(restoreCompanionBounds({ x: Number.NaN, y: 1, width: 1, height: 1 }, area)).toEqual(defaultCompanionBounds(area));
  });

  it("uses the same clamp in the desktop app", () => {
    const between = (text: string) => {
      const lines = text.split("\n");
      const start = lines.findIndex((line) => line.startsWith("// BEGIN clampCompanionBounds"));
      const end = lines.findIndex((line) => line.startsWith("// END clampCompanionBounds"));
      expect(start).toBeGreaterThanOrEqual(0);
      expect(end).toBeGreaterThan(start);
      return lines.slice(start + 1, end).join("\n");
    };
    const shared = between(readFileSync(resolve(__dirname, "../services/companionWindow.ts"), "utf8"));
    const desktop = between(readFileSync(resolve(__dirname, "../../electron-main.ts"), "utf8"));
    expect(desktop).toBe(shared);
  });

  it("asks the desktop app only to hide, with a fresh hash each time", () => {
    const first = desktopHideHash();
    const second = desktopHideHash();
    expect(first).not.toBe(second);
    for (const hash of [first, second, "#companion-hide"]) expect(DESKTOP_HIDE_PATTERN.test(hash)).toBe(true);
    for (const hash of ["#companion-minimize", "#companion-hide-x", "#companion-hide-1;close", "#/companion-hide"]) expect(DESKTOP_HIDE_PATTERN.test(hash)).toBe(false);
    expect(desktopWindowHandles("hide")).toBe(true);
    // Minimize stays in the page: an OS-minimized window without a taskbar entry can't come back on Windows or Linux.
    expect(desktopWindowHandles("minimize")).toBe(false);
  });

  it("keeps the desktop window reachable and never outliving the main window", () => {
    const main = readFileSync(resolve(__dirname, "../../electron-main.ts"), "utf8");
    expect(main).toContain(`/${DESKTOP_HIDE_PATTERN.source}/.test(hash)`);
    expect(main).not.toContain("companion-minimize");
    expect(main).not.toMatch(/window\.minimize\(\)/);
    expect(main).toMatch(/skipTaskbar: true/);
    expect(main).toMatch(/minimizable: false/);
    // The tray brings back a window that is on but out of sight, instead of turning it off.
    expect(main).toMatch(/label: "Companion Window"[^\n]*click: \(\) => toggleCompanionFromTray\(\)/);
    expect(main).toMatch(/companionSettings\.enabled === true && companionWindowOutOfSight\(\)/);
    expect(main).toContain('label: "Show Companion"');
    // Closing the main window closes the companion but keeps it turned on for next time.
    expect(main).toMatch(/closingWithMainWindow = true;\s*companionWindow\.close\(\);/);
    expect(main).toMatch(/!quitting && !closingWithMainWindow && companionSettings\.enabled/);
  });

  it("minimizes, restores, hides and shows", () => {
    expect(nextCompanionView("open", "minimize")).toBe("minimized");
    expect(nextCompanionView("minimized", "restore")).toBe("open");
    expect(nextCompanionView("open", "toggle-minimized")).toBe("minimized");
    expect(nextCompanionView("minimized", "toggle-minimized")).toBe("open");
    expect(nextCompanionView("open", "hide")).toBe("hidden");
    expect(nextCompanionView("hidden", "minimize")).toBe("hidden");
    expect(nextCompanionView("hidden", "restore")).toBe("hidden");
    expect(nextCompanionView("hidden", "show")).toBe("open");
  });

  it("persists the view, and survives storage that throws", () => {
    const store = memoryStorage();
    expect(saveCompanionView("minimized", store)).toBe(true);
    expect(readCompanionView(store)).toBe("minimized");
    expect(readCompanionView(memoryStorage({ "hannah.companion.window.view": "exploded" }))).toBe("open");
    expect(saveCompanionView("hidden", brokenStorage)).toBe(false);
    expect(readCompanionView(brokenStorage)).toBe("open");
  });

  it("passes signals between windows, accepting only well-formed messages", () => {
    const now = 1_000_000;
    const main = signals({ speaking: true, emotion: "happy", idleMs: 5000, windowHidden: true });
    const shared = shareableSignals(main, now);
    expect(shared).not.toHaveProperty("windowHidden");
    expect(shared.idleSince).toBe(now - 5000);
    const message = readCompanionMessage(JSON.parse(JSON.stringify({ type: "signals", signals: shared })));
    expect(message?.type).toBe("signals");
    const received = signalsFromShared(message?.type === "signals" ? message.signals : null, false, now + 1000);
    expect(received).toEqual({ ...main, idleMs: 6000, windowHidden: false });
    expect(resolveCompanionState(received)).toBe("speaking");

    expect(readCompanionMessage({ type: "hello" })).toEqual({ type: "hello" });
    expect(readCompanionMessage({ type: "run", command: "rm -rf /" })).toBeNull();
    expect(readCompanionMessage("signals")).toBeNull();
    const odd = readCompanionMessage({ type: "signals", signals: { speaking: "yes", emotion: "evil", idleSince: "soon" } });
    expect(odd?.type === "signals" && odd.signals.speaking).toBe(false);
    expect(odd?.type === "signals" && odd.signals.emotion).toBe("neutral");
    expect(signalsFromShared(null, true)).toEqual({ ...DEFAULT_SIGNALS, windowHidden: true });
  });
});

describe("2D companion", () => {
  it("is an accessible SVG named after the state, with no WebGL", () => {
    for (const state of COMPANION_STATES) {
      const html = renderToStaticMarkup(createElement(CompanionFallback, { state }));
      expect(html).toContain('role="img"');
      expect(html).toMatch(/aria-label="HANNAH companion, 2D portrait: [^"]+"/);
      expect(html).toContain(`data-companion-state="${state}"`);
      expect(html).not.toMatch(/<canvas/i);
      expect(html).toContain("prefers-reduced-motion: reduce");
    }
    expect(renderToStaticMarkup(createElement(CompanionFallback, { state: "warning" }))).toContain("needs your attention");
  });

  it("animates only when allowed", () => {
    expect(renderToStaticMarkup(createElement(CompanionFallback, { state: "speaking" }))).toContain("cf-anim");
    const still = renderToStaticMarkup(createElement(CompanionFallback, { state: "speaking", still: true }));
    expect(still).not.toMatch(/class="cf-root[^"]*cf-anim/);
    expect(still).toContain('data-companion-mode="static"');
  });

  it("lets Full motion override the system's reduced-motion setting", () => {
    expect(renderToStaticMarkup(createElement(CompanionFallback, { state: "speaking" }))).toMatch(/class="cf-root[^"]*cf-system/);
    const full = renderToStaticMarkup(createElement(CompanionFallback, { state: "speaking", followSystemMotion: false }));
    expect(full).not.toMatch(/class="cf-root[^"]*cf-system/);
    expect(full).toContain("cf-anim");
    // The reduced-motion rule only applies under cf-system.
    expect(full).toMatch(/prefers-reduced-motion: reduce\)\{\.cf-system \*/);
  });

  it("uses the HANNAH palette", () => {
    const html = renderToStaticMarkup(createElement(CompanionFallback, { state: "idle" })).toLowerCase();
    for (const colour of ["#f5f2ec", "#0d1b3d", "#2f7bff", "#8b5cf6"]) expect(html).toContain(colour);
  });
});
