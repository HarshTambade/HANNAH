import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import HannahOSFirstRun, { FirstRunWizard } from "../components/firstrun/HannahOSFirstRun";
import { ROUTING_MODES } from "../services/ModelRouting";
import {
  FIRST_RUN_DONE_KEY, FIRST_RUN_STEP_KEY, FIRST_RUN_STEPS, installModelRequest, isFirstRunDone, markFirstRunDone, nextStep, previousStep, PRIVACY_MODES,
  readModelAdvice, resetFirstRun, resetFirstRunMemory, routingModeForPrivacy, savedStep, saveStep, shouldShowFirstRun, type FirstRunStep, type KeyValueStore,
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
