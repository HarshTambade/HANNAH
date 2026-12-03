import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import HannahOSFirstRun, { FirstRunWizard } from "../components/firstrun/HannahOSFirstRun";
import RunSetupAgain, { runSetupAgainUnavailable } from "../components/settings/RunSetupAgain";
import { OSPrivacyLine } from "../components/settings/PrivacySection";
import { ROUTING_MODES } from "../services/ModelRouting";
import type { SettingsEnvironment } from "../services/settingsMap";
import {
  FIRST_RUN_DONE_KEY, FIRST_RUN_NOT_MOUNTED, FIRST_RUN_RESET_EVENT, FIRST_RUN_STEP_KEY, FIRST_RUN_STEPS, installModelRequest, isFirstRunDone, isFirstRunMounted,
  markFirstRunDone, nextStep, previousStep, PRIVACY_MODES, readModelAdvice, registerFirstRunMount, requestFirstRunAgain, resetFirstRun, resetFirstRunMemory,
  routingModeForPrivacy, savedStep, saveStep, shouldShowFirstRun, subscribeFirstRunMount, watchFirstRun, type FirstRunStep, type KeyValueStore,
} from "../services/firstRun";

function memoryStore(): KeyValueStore & { data: Map<string, string> } {
  const data = new Map<string, string>();
  return { data, getItem: (key) => data.get(key) ?? null, setItem: (key, value) => { data.set(key, value); }, removeItem: (key) => { data.delete(key); } };
}

const throwing: KeyValueStore = {
  getItem: () => { throw new Error("SecurityError"); },
  setItem: () => { throw new Error("QuotaExceededError"); },
  removeItem: () => { throw new Error("SecurityError"); },
};

afterEach(() => resetFirstRunMemory());

describe("HANNAH OS first run: steps", () => {
  it("runs privacy, providers, local model, voice, character, then the desktop", () => {
    expect(FIRST_RUN_STEPS).toEqual(["privacy", "providers", "model", "voice", "character", "desktop"]);
    const walked: FirstRunStep[] = [FIRST_RUN_STEPS[0]];
    let step: FirstRunStep | null = FIRST_RUN_STEPS[0];
    while ((step = nextStep(step))) walked.push(step);
    expect(walked).toEqual([...FIRST_RUN_STEPS]);
    expect(nextStep("desktop")).toBeNull();
    expect(previousStep("privacy")).toBeNull();
    expect(previousStep("model")).toBe("providers");
  });

  it("lets every step be skipped: Next/Skip moves on without applying anything", () => {
    const html = (step: FirstRunStep) => renderToStaticMarkup(createElement(FirstRunWizard, { step, onStep: () => undefined, onDone: () => undefined, onLeave: () => undefined }));
    for (const step of ["privacy", "model", "character"] as const) {
      const markup = html(step);
      expect(markup, step).toMatch(/Skip this step|Next/);
      expect(markup, step).toContain("Skip setup");
    }
    const last = html("desktop");
    expect(last).toContain("Go to desktop");
    expect(last).not.toContain("Skip setup");
  });

  it("says GNOME's setup already did language, network and the account", () => {
    const markup = renderToStaticMarkup(createElement(FirstRunWizard, { step: "privacy", onStep: () => undefined, onDone: () => undefined, onLeave: () => undefined }));
    expect(markup).toContain("Language, Network, Your computer account were set up by GNOME");
    for (const mode of PRIVACY_MODES) expect(markup).toContain(mode.meaning.replace(/'/g, "&#x27;"));
  });

  it("calls the character choice when wired, and says it isn't in this build when not", () => {
    const without = renderToStaticMarkup(createElement(FirstRunWizard, { step: "character", onStep: () => undefined, onDone: () => undefined, onLeave: () => undefined }));
    expect(without).toContain("not in this build");
    const withChoice = renderToStaticMarkup(createElement(FirstRunWizard, { step: "character", onStep: () => undefined, onDone: () => undefined, onLeave: () => undefined, onCharacterChoice: vi.fn() }));
    expect(withChoice).toContain("Show the companion");
    expect(withChoice).toContain("Keep it hidden");
  });

  it("renders nothing until HANNAH OS is confirmed (no bridge in tests)", () => {
    expect(renderToStaticMarkup(createElement(HannahOSFirstRun))).toBe("");
  });
});

describe("HANNAH OS first run: done flag", () => {
  it("is shown only on HANNAH OS and only until done", () => {
    const store = memoryStore();
    expect(shouldShowFirstRun(false, store)).toBe(false);
    expect(shouldShowFirstRun(true, store)).toBe(true);
    expect(markFirstRunDone(store)).toBe(true);
    expect(store.data.get(FIRST_RUN_DONE_KEY)).toBe("1");
    resetFirstRunMemory();
    expect(isFirstRunDone(store)).toBe(true);
    expect(shouldShowFirstRun(true, store)).toBe(false);
  });

  it("runs again after reset, from the first step", () => {
    const store = memoryStore();
    saveStep("voice", store);
    markFirstRunDone(store);
    expect(store.data.has(FIRST_RUN_STEP_KEY)).toBe(false);
    expect(resetFirstRun(store)).toBe(true);
    expect(isFirstRunDone(store)).toBe(false);
    expect(savedStep(store)).toBe("privacy");
  });

  it("resumes at the saved step and ignores junk", () => {
    const store = memoryStore();
    saveStep("model", store);
    expect(savedStep(store)).toBe("model");
    store.data.set(FIRST_RUN_STEP_KEY, "format-disk");
    expect(savedStep(store)).toBe("privacy");
  });

  it("survives storage that throws: done holds in memory for this run, never crashes", () => {
    expect(isFirstRunDone(throwing)).toBe(false);
    expect(markFirstRunDone(throwing)).toBe(false);
    expect(isFirstRunDone(throwing)).toBe(true);
    expect(shouldShowFirstRun(true, throwing)).toBe(false);
    expect(() => saveStep("voice", throwing)).not.toThrow();
    expect(resetFirstRun(throwing)).toBe(false);
    expect(isFirstRunDone(throwing)).toBe(false);
    saveStep("voice", throwing);
    expect(savedStep(throwing)).toBe("voice");
    expect(markFirstRunDone(null)).toBe(false);
    expect(isFirstRunDone(null)).toBe(true);
  });
});

describe("HANNAH OS first run: privacy and local model", () => {
  it("maps each privacy mode to an existing app routing mode, never to the cloud unless asked", () => {
    for (const mode of PRIVACY_MODES) expect(ROUTING_MODES.map((item) => item.id)).toContain(routingModeForPrivacy(mode.id));
    expect(PRIVACY_MODES.map((mode) => mode.id)).toEqual(["local", "private", "cloud", "hybrid"]);
    expect(routingModeForPrivacy("local")).toBe("private");
    expect(routingModeForPrivacy("private")).toBe("private");
    expect(routingModeForPrivacy("hybrid")).toBe("private");
    expect(routingModeForPrivacy("cloud")).toBe("balanced");
  });

  it("reads hannah_os/models.py recommendations and drops malformed entries", () => {
    const advice = readModelAdvice({
      recommendations: [
        { model: "qwen2.5:7b-instruct-q4_K_M", family: "qwen2.5", quant: "q4_K_M", approxMemory: 6_000_000_000, approxDownload: 4_700_000_000, runsOn: "gpu", installed: false, score: 12, reasons: ["fits in GPU memory", "good at chat"] },
        { model: "llama3.2:3b", approxMemory: 3_000_000_000, approxDownload: null, runsOn: "cpu", installed: true, reasons: ["already downloaded"] },
        { family: "nameless" },
        "junk",
      ],
      wontFit: [{ model: "llama3.1:70b", approxMemory: 45e9, reason: "needs more memory than is free" }, { reason: "no model" }],
      notes: ["Local models cost nothing per request.", 7],
    });
    expect(advice.suggestions.map((item) => item.name)).toEqual(["qwen2.5:7b-instruct-q4_K_M", "llama3.2:3b"]);
    expect(advice.suggestions[0]).toMatchObject({ installed: false, approxDownloadBytes: 4_700_000_000, runsOn: "gpu", reasons: ["fits in GPU memory", "good at chat"] });
    expect(advice.suggestions[1].approxDownloadBytes).toBeNull();
    expect(advice.wontFit).toEqual([{ name: "llama3.1:70b", reason: "needs more memory than is free" }]);
    expect(advice.notes).toEqual(["Local models cost nothing per request."]);
    expect(readModelAdvice(null)).toEqual({ suggestions: [], wontFit: [], notes: [] });
  });

  it("only ever asks to install a model, as a request for HANNAH OS to plan", () => {
    expect(installModelRequest("llama3.2:3b")).toBe("Download and set up the local model llama3.2:3b");
    expect(installModelRequest("x".repeat(500)).length).toBeLessThan(260);
  });
});

const osEnv: SettingsEnvironment = { desktopApp: true, hannahOS: "up", signedIn: true, devBuild: false, notifications: true, companionCharacter: false };
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("HANNAH OS first run: mounted in the app, and Run setup again", () => {
  it("says 'Not in this build' and disables Run setup again while no first run is mounted", () => {
    expect(isFirstRunMounted()).toBe(false);
    expect(runSetupAgainUnavailable(osEnv, false)).toBe(FIRST_RUN_NOT_MOUNTED);
    const markup = renderToStaticMarkup(createElement(RunSetupAgain, { env: osEnv }));
    expect(markup).toContain("Not in this build");
    expect(markup).toMatch(/<button[^>]* disabled=""/);
  });

  it("refuses the request, and changes nothing, when nothing is mounted to hear it", () => {
    const store = memoryStore();
    markFirstRunDone(store);
    const target = new EventTarget();
    const heard = vi.fn();
    target.addEventListener(FIRST_RUN_RESET_EVENT, heard);
    expect(requestFirstRunAgain(target, store)).toEqual({ ok: false, message: FIRST_RUN_NOT_MOUNTED });
    expect(heard).not.toHaveBeenCalled();
    expect(store.data.get(FIRST_RUN_DONE_KEY)).toBe("1");
  });

  it("enables Run setup again once a first run is mounted, and the HANNAH OS reason still wins", () => {
    const changed = vi.fn();
    const unsubscribe = subscribeFirstRunMount(changed);
    const unregister = registerFirstRunMount();
    expect(changed).toHaveBeenCalledTimes(1);
    expect(runSetupAgainUnavailable(osEnv, true)).toBeNull();
    expect(runSetupAgainUnavailable({ ...osEnv, hannahOS: "service-down" }, true)).toMatch(/Intelligence Service/);
    const markup = renderToStaticMarkup(createElement(RunSetupAgain, { env: osEnv }));
    expect(markup).not.toContain("Not in this build");
    expect(markup).not.toMatch(/<button[^>]* disabled=""/);
    unregister();
    unregister();
    expect(isFirstRunMounted()).toBe(false);
    expect(changed).toHaveBeenCalledTimes(2);
    unsubscribe();
  });

  it("a mounted first run (stub bridge: service up) opens, finishes, then opens again at privacy on Run setup again", async () => {
    const store = memoryStore();
    const target = new EventTarget();
    const available = vi.fn(async () => true);
    const opened: FirstRunStep[] = [];
    const stop = watchFirstRun({ target, available, open: (step) => opened.push(step), store });
    expect(isFirstRunMounted()).toBe(true);
    await flush();
    expect(opened).toEqual(["privacy"]);

    saveStep("voice", store);
    markFirstRunDone(store);
    const result = requestFirstRunAgain(target, store);
    expect(result).toMatchObject({ ok: true, saved: true, message: "Setup opens again now." });
    await flush();
    expect(opened).toEqual(["privacy", "privacy"]);
    expect(available).toHaveBeenCalledTimes(2);

    stop();
    expect(isFirstRunMounted()).toBe(false);
    target.dispatchEvent(new Event(FIRST_RUN_RESET_EVENT));
    await flush();
    expect(opened).toHaveLength(2);
  });

  it("a mounted first run stays closed when HANNAH OS isn't there or the bridge throws, and resumes a saved step", async () => {
    const target = new EventTarget();
    const opened: FirstRunStep[] = [];
    const stopDown = watchFirstRun({ target, available: async () => false, open: (step) => opened.push(step), store: memoryStore() });
    const stopThrow = watchFirstRun({ target, available: async () => { throw new Error("bridge gone"); }, open: (step) => opened.push(step), store: memoryStore() });
    await flush();
    expect(opened).toEqual([]);
    stopDown();
    stopThrow();

    const store = memoryStore();
    saveStep("model", store);
    const stop = watchFirstRun({ target, available: async () => true, open: (step) => opened.push(step), store });
    await flush();
    expect(opened).toEqual(["model"]);
    stop();
  });

  it("the component itself uses watchFirstRun on window, so mounting it is what enables Run setup again", () => {
    const source = readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../components/firstrun/HannahOSFirstRun.tsx"), "utf8");
    expect(source).toMatch(/watchFirstRun\(\{\s*target: window/);
  });
});

describe("HANNAH OS first run: one privacy read per screen", () => {
  it("OSPrivacyLine shows the state it is given and asks the bridge for nothing itself", () => {
    const hello = { privacy: "local" } as Parameters<typeof OSPrivacyLine>[0]["state"]["hello"];
    const markup = renderToStaticMarkup(createElement(OSPrivacyLine, { onHannahOS: true, state: { hello, error: "" } }));
    expect(markup).toContain("HANNAH OS privacy mode: Local");
    expect(renderToStaticMarkup(createElement(OSPrivacyLine, { onHannahOS: true, state: { hello: null, error: "no answer" } }))).toContain("not reported");
    expect(renderToStaticMarkup(createElement(OSPrivacyLine, { onHannahOS: false, state: { hello, error: "" } }))).toBe("");
    const source = readFileSync(path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../components/firstrun/HannahOSFirstRun.tsx"), "utf8");
    expect(source.match(/useOSPrivacy\(/g)).toHaveLength(1);
  });
});
