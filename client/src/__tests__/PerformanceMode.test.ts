import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import {
  applyPerformanceTier,
  decidePerformanceTier,
  LAST_TIER_KEY,
  PERFORMANCE_SETTING_KEY,
  readPerformanceSetting,
  readPerformanceSignals,
  type PerformanceSignals,
} from "../services/performanceMode";
import { decideCompanionMode, type GpuProbe } from "../services/avatar/gpuSupport";
import { COMPANION_3D_CHOSEN_KEY, rememberDisplayChoice, threeDChosenExplicitly } from "../services/avatar/companionPrefs";
import { nextCheckDelay } from "../services/LocalChannels";

vi.mock("../services/DesktopFiles", () => ({ desktopFilesAvailable: () => false, hannahDesktop: () => ({}) }));
vi.mock("../services/api", () => ({ apiFetch: vi.fn(), apiUrl: (path: string) => path }));
vi.mock("../services/ModelRouting", () => ({ routingRequest: () => ({}) }));

const fast: PerformanceSignals = { deviceMemoryGb: 8, cpuCores: 8, webgl: true, renderer: "ANGLE (Apple, Apple M2, OpenGL 4.1)", saveData: false, slowFramesSeen: false };

function memoryStorage(initial: Record<string, string> = {}) {
  const values = new Map(Object.entries(initial));
  return {
    getItem: (key: string) => values.get(key) ?? null,
    setItem: (key: string, value: string) => { values.set(key, value); },
    values,
  };
}

describe("performance tier decision", () => {
  it("auto picks full on a capable device", () => {
    expect(decidePerformanceTier("auto", fast)).toEqual({ setting: "auto", tier: "full", autoTier: "full", reasons: [] });
  });

  it("auto picks lite for each low-end signal, and says why", () => {
    const cases: Array<[Partial<PerformanceSignals>, string]> = [
      [{ deviceMemoryGb: 4 }, "low-memory"],
      [{ deviceMemoryGb: 2 }, "low-memory"],
      [{ cpuCores: 4 }, "few-cores"],
      [{ webgl: false }, "no-webgl"],
      [{ renderer: "ANGLE (Google, Vulkan 1.3.0 (SwiftShader Device (Subzero)), SwiftShader driver)" }, "software-renderer"],
      [{ renderer: "llvmpipe (LLVM 15.0.7, 256 bits)" }, "software-renderer"],
      [{ renderer: "Microsoft Basic Render Driver" }, "software-renderer"],
      [{ saveData: true }, "save-data"],
      [{ slowFramesSeen: true }, "slow-frames"],
    ];
    for (const [change, reason] of cases) {
      const decision = decidePerformanceTier("auto", { ...fast, ...change });
      expect(decision.tier).toBe("lite");
      expect(decision.reasons).toEqual([reason]);
    }
  });

  it("treats unreported memory or cores as unknown, not low", () => {
    expect(decidePerformanceTier("auto", { ...fast, deviceMemoryGb: null, cpuCores: null }).tier).toBe("full");
    expect(decidePerformanceTier("auto", { ...fast, deviceMemoryGb: 8, cpuCores: 6 }).tier).toBe("full");
  });

  it("an explicit setting wins over the device, and auto's choice is still reported", () => {
    const slow = { ...fast, deviceMemoryGb: 2, cpuCores: 2 };
    expect(decidePerformanceTier("full", slow)).toMatchObject({ tier: "full", autoTier: "lite", reasons: ["low-memory", "few-cores"] });
    expect(decidePerformanceTier("lite", fast)).toMatchObject({ tier: "lite", autoTier: "full", reasons: [] });
  });

  it("reads the setting from storage, defaulting to auto", () => {
    expect(readPerformanceSetting(memoryStorage())).toBe("auto");
    expect(readPerformanceSetting(memoryStorage({ [PERFORMANCE_SETTING_KEY]: "lite" }))).toBe("lite");
    expect(readPerformanceSetting(memoryStorage({ [PERFORMANCE_SETTING_KEY]: "turbo" }))).toBe("auto");
  });

  it("builds signals from the shared GPU probe, the data saver and the remembered watchdog trip", () => {
    vi.stubGlobal("navigator", { connection: { saveData: true } });
    const probe = { webgl: true, renderer: "llvmpipe", deviceMemoryGb: 4, cpuCores: 2 };
    expect(readPerformanceSignals(probe, memoryStorage({ "hannah.perf.slowFrames": "1" }))).toEqual({
      deviceMemoryGb: 4, cpuCores: 2, webgl: true, renderer: "llvmpipe", saveData: true, slowFramesSeen: true,
    });
  });

  it("remembers the applied tier so boot.js can apply it before the next first paint", () => {
    const store = memoryStorage();
    applyPerformanceTier(decidePerformanceTier("lite", fast), store);
    expect(store.values.get(LAST_TIER_KEY)).toBe("lite");
    const boot = readFileSync(resolve(__dirname, "../../public/boot.js"), "utf8");
    expect(boot).toContain(`"${LAST_TIER_KEY}"`);
    expect(boot).toContain('setAttribute("data-perf", tier)');
  });
});

describe("lite mode and the companion", () => {
  const capable: GpuProbe = { webgl2: true, webgl: true, renderer: "ANGLE (NVIDIA)", deviceMemoryGb: 8, cpuCores: 8, reducedMotion: false };

  it("defaults to the 2D portrait in lite mode, unless 3D was chosen", () => {
    expect(decideCompanionMode(capable, { display: "3d", motion: "system" }, false, true)).toEqual({ mode: "2d", reasons: ["lite-mode"], reducedMotion: false });
    expect(decideCompanionMode(capable, { display: "3d", motion: "system" }, false, false).mode).toBe("3d");
    // A device that can't draw 3D gives its own reason, not lite mode's.
    expect(decideCompanionMode({ ...capable, webgl: false, webgl2: false }, { display: "3d", motion: "system" }, false, true).reasons).toEqual(["no-webgl"]);
    expect(decideCompanionMode(capable, { display: "2d", motion: "system" }, false, true).reasons).toEqual(["user-choice"]);
  });

  it("remembers an explicit 3D choice, and forgets it when 2D or hidden is picked", () => {
    const store = memoryStorage();
    expect(threeDChosenExplicitly(store)).toBe(false);
    rememberDisplayChoice("3d", store);
    expect(store.values.get(COMPANION_3D_CHOSEN_KEY)).toBe("1");
    expect(threeDChosenExplicitly(store)).toBe(true);
    rememberDisplayChoice("2d", store);
    expect(threeDChosenExplicitly(store)).toBe(false);
  });

  it("keeps three.js out of the light companion module", () => {
    const scene = readFileSync(resolve(__dirname, "../components/AvatarScene.tsx"), "utf8");
    expect(scene).not.toMatch(/from "(three|three-stdlib|@react-three\/[a-z]+)"/);
    expect(scene).toContain('lazy(() => import("./Avatar3DStage"))');
    for (const file of ["../App.tsx", "../components/LandingPage.tsx", "../components/CompanionWindow.tsx"]) {
      expect(readFileSync(resolve(__dirname, file), "utf8")).not.toMatch(/from "\.\/(components\/)?Avatar3DStage"/);
    }
  });

  it("pauses the 3D render loop while hidden or off screen, and caps lite at 30 fps", () => {
    const stage = readFileSync(resolve(__dirname, "../components/Avatar3DStage.tsx"), "utf8");
    expect(stage).toContain('frameloop="demand"');
    expect(stage).toContain("<RenderDriver active={!pageHidden && onScreen} fps={lite ? LITE_FPS : null} />");
    expect(stage).toMatch(/powerPreference: lite \? "low-power"/);
    expect(stage).toMatch(/antialias: !lite/);
  });
});

describe("background checks in lite mode", () => {
  it("slows the chat-apps check only in lite mode while hidden", () => {
    expect(nextCheckDelay(5000, { lite: false, hidden: true })).toBe(5000);
    expect(nextCheckDelay(5000, { lite: true, hidden: false })).toBe(5000);
    expect(nextCheckDelay(5000, { lite: true, hidden: true })).toBe(20000);
  });
});
