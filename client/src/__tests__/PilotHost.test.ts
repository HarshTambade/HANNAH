import { describe, expect, it, vi } from "vitest";
import type { ControlObservation, PilotCapture } from "../services/DesktopFiles";
import {
  actRectToFrame, desktopPilotHost, fitWithin, frameToAct, normalizeKeys, PILOT_DISCLOSURE_KEY, PILOT_KEYS, PILOT_PUSH_TO_TALK_EVENT,
  PILOT_STOP_EVENT, privateMasks, readPilotPrefs, toControlAct, type FrameGeometry, type FrameImageOps,
} from "../services/pilot/host";
import type { PilotRun } from "../services/pilot/protocol";

function memoryStore(values: Record<string, string> = {}) {
  const map = new Map(Object.entries(values));
  return { getItem: (key: string) => map.get(key) ?? null, setItem: (key: string, value: string) => { map.set(key, value); }, removeItem: (key: string) => { map.delete(key); } };
}

// Display 2: 1440×900 points at x=1920 with scale 2; Windows control speaks physical pixels (actRect).
const display = { id: "2", bounds: { x: 1920, y: 0, width: 1440, height: 900 }, scaleFactor: 2, actRect: { x: 3840, y: 0, width: 2880, height: 1800 } };
const geometry: FrameGeometry = { width: 1280, height: 800, display };

function observation(overrides: Partial<ControlObservation> = {}): ControlObservation {
  return {
    observationId: "obs-1", observedAt: 1, app: { name: "Mail", bundleId: "com.apple.mail" },
    window: { title: "Inbox", index: 0, frame: { x: 3840 + 288, y: 180, width: 1440, height: 900 } },
    windows: [{ index: 0, title: "Inbox", minimized: false }], focused: null, dialogs: [], errors: [], text: "", truncated: false,
    elements: [{ path: "0.1", role: "Button", label: "Send", frame: { x: 3840 + 576, y: 360, width: 144, height: 72 } }],
    ...overrides,
  };
}

function fakeDesktop(options: { session?: "inactive" | "controlling"; shot?: Partial<PilotCapture>; observe?: ControlObservation } = {}) {
  let session = options.session ?? "inactive";
  const calls: Array<[string, unknown]> = [];
  const record = <T,>(name: string, value: T) => async (arg?: unknown) => { calls.push([name, arg]); return value; };
  const desktop = {
    controlStatus: vi.fn(async () => ({ platform: "win32", available: true, reason: null, accessibility: true, screenRecording: true, frontmost: null, session: { state: session, startedAt: null, expiresAt: null, stopShortcut: "" } })),
    startControl: vi.fn(async (arg: unknown) => { calls.push(["startControl", arg]); session = "controlling"; return { state: "controlling" as const, startedAt: 1, expiresAt: 2, stopShortcut: "" }; }),
    startControlTask: vi.fn(record("startControlTask", { id: "task_1", request: "", plan: [], status: "planned" as const, createdAt: 1, finishedAt: null, actions: [], observations: 0, failure: null, summary: null })),
    finishControlTask: vi.fn(record("finishControlTask", {} as never)),
    observeScreen: vi.fn(record("observeScreen", options.observe ?? observation())),
    controlAct: vi.fn(record("controlAct", { taskId: "task_1", action: "click" as const, status: "action-confirmed" as const, verification: { confirmed: true, evidence: "changed" }, note: "Confirmed." })),
    runningApps: vi.fn(record("runningApps", { apps: [{ name: "Notepad", bundleId: "notepad", active: false }] })),
    focusApp: vi.fn(record("focusApp", { app: "Notepad", frontmost: true })),
    openApp: vi.fn(record("openApp", { app: { id: "calc", name: "Calculator" }, folder: null, verified: true, alreadyRunning: false, outcome: "Opened Calculator." })),
    browserOpen: vi.fn(record("browserOpen", { title: "Example", url: "https://example.com", text: "", textTruncated: false, elements: [] })),
    pilotRunState: vi.fn(record("pilotRunState", { active: true, mode: "drive", escape: true })),
    pilotOverlay: vi.fn(record("pilotOverlay", { shown: true })),
    pilotConfirm: vi.fn(record("pilotConfirm", { go: true, via: "now" })),
    pilotCapture: vi.fn(record("pilotCapture", { image: "BIG", mediaType: "image/jpeg" as const, width: 2560, height: 1600, windows: [], capturedAt: 5, session: { state: "observing" as const, startedAt: 1, expiresAt: 2, captures: 1 }, display, ...options.shot })),
    pilotExpectPointer: vi.fn(record("pilotExpectPointer", { expected: true })),
  };
  return { desktop, calls };
}

function fakeFrames(fingerprints: string[] = ["a"]) {
  let index = 0;
  const render = vi.fn<FrameImageOps["render"]>(async () => ({ base64: "SMALL", fingerprint: fingerprints[Math.min(index++, fingerprints.length - 1)] }));
  return { render };
}

const accepted = () => memoryStore({ [PILOT_DISCLOSURE_KEY]: "1" });
const run = (state: PilotRun["state"], id = "run-1", mode: PilotRun["mode"] = "drive"): PilotRun => ({ id, request: "send it", mode, state, startedAt: 1, finishedAt: null, steps: [], summary: state === "done" ? "Sent." : null, error: null, sharing: null });

describe("Pilot geometry", () => {
  it("cuts frames to at most 1280 px wide", () => {
    expect(fitWithin(2560, 1600)).toEqual({ width: 1280, height: 800 });
    expect(fitWithin(1024, 768)).toEqual({ width: 1024, height: 768 });
    expect(fitWithin(0, 10)).toEqual({ width: 0, height: 0 });
  });

  it("maps frame pixels to computer control's coordinates and back", () => {
    expect(frameToAct({ x: 640, y: 400 }, geometry)).toEqual({ x: 3840 + 1440, y: 900 });
    expect(actRectToFrame({ x: 3840 + 288, y: 180, width: 1440, height: 900 }, geometry)).toEqual({ x: 128, y: 80, width: 640, height: 400 });
  });

  it("private masks cover everything but the window, and refuse a window that isn't on the frame", () => {
    const masks = privateMasks({ x: 128, y: 80, width: 640, height: 400 }, { width: 1280, height: 800 })!;
    expect(masks).toEqual([
      { x: 0, y: 0, width: 1280, height: 80 },
      { x: 0, y: 480, width: 1280, height: 320 },
      { x: 0, y: 80, width: 128, height: 400 },
      { x: 768, y: 80, width: 512, height: 400 },
    ]);
    expect(privateMasks({ x: -2000, y: 0, width: 800, height: 600 }, { width: 1280, height: 800 })).toBeNull();
    expect(privateMasks({ x: 1279, y: 799, width: 400, height: 400 }, { width: 1280, height: 800 })).toBeNull();
  });
});

describe("Pilot commands → computer control", () => {
  const drive = { mode: "drive" as const, geometry, mac: false };
  it("maps element commands to element actions with the element's path", () => {
    expect(toControlAct({ kind: "press-element", element: 3 }, { ...drive, mode: "background", elementPath: "0.3" })).toEqual({ kind: "act", request: { action: "press", path: "0.3" } });
    expect(toControlAct({ kind: "type-element", element: 3, text: "hi" }, { ...drive, mode: "background", elementPath: "0.3" })).toEqual({ kind: "act", request: { action: "set-value", path: "0.3", text: "hi" } });
    expect(toControlAct({ kind: "focus-element", element: 3 }, { ...drive, elementPath: "0.3" })).toEqual({ kind: "act", request: { action: "focus", path: "0.3" } });
    expect(toControlAct({ kind: "press-element", element: 9 }, drive).kind).toBe("refuse");
  });

  it("maps point and input commands in Drive", () => {
    expect(toControlAct({ kind: "click", x: 640, y: 400, button: "left", count: 1 }, drive)).toEqual({ kind: "act", request: { action: "click", x: 5280, y: 900 }, pointer: { x: 640, y: 400 } });
    expect(toControlAct({ kind: "click", x: 0, y: 0, button: "right", count: 1 }, drive)).toMatchObject({ request: { action: "right-click", x: 3840, y: 0 } });
    expect(toControlAct({ kind: "click", x: 0, y: 0, button: "left", count: 2 }, drive)).toMatchObject({ request: { action: "double-click" } });
    expect(toControlAct({ kind: "double", x: 0, y: 0 }, drive)).toMatchObject({ request: { action: "double-click" } });
    expect(toControlAct({ kind: "drag", fromX: 0, fromY: 0, toX: 1280, toY: 800 }, drive)).toMatchObject({ request: { action: "drag", fromX: 3840, fromY: 0, toX: 6720, toY: 1800 }, pointer: { x: 1280, y: 800 } });
    expect(toControlAct({ kind: "scroll", x: 640, y: 400, dx: 0, dy: -3 }, drive)).toMatchObject({ request: { action: "scroll", x: 5280, y: 900, dx: 0, dy: -3 } });
    expect(toControlAct({ kind: "type", text: "hello" }, drive)).toEqual({ kind: "act", request: { action: "type", text: "hello" } });
    expect(toControlAct({ kind: "press", keys: ["Ctrl", "Shift", "T"] }, drive)).toEqual({ kind: "act", request: { action: "key", key: "t", modifiers: ["ctrl", "shift"] } });
    expect(toControlAct({ kind: "open", target: "Notepad" }, drive)).toEqual({ kind: "open", target: "Notepad" });
    expect(toControlAct({ kind: "click", x: 1, y: 1, button: "middle", count: 1 }, drive).kind).toBe("refuse");
    expect(toControlAct({ kind: "click", x: 1, y: 1, button: "left", count: 1 }, { ...drive, geometry: null }).kind).toBe("refuse");
  });

  it("Background never moves the pointer; Guide and Dry-run post nothing", () => {
    const background = { ...drive, mode: "background" as const };
    for (const command of [
      { kind: "click", x: 1, y: 1, button: "left", count: 1 }, { kind: "double", x: 1, y: 1 }, { kind: "move", x: 1, y: 1 },
      { kind: "drag", fromX: 0, fromY: 0, toX: 1, toY: 1 }, { kind: "hold-mouse", button: "left" },
    ] as const) {
      const plan = toControlAct(command, background);
      expect(plan.kind, command.kind).toBe("refuse");
      expect(plan.kind === "refuse" && plan.message).toMatch(/never moves your pointer/);
    }
    expect(toControlAct({ kind: "scroll", x: 640, y: 400, dx: 0, dy: 3 }, background)).toEqual({ kind: "act", request: { action: "scroll", dx: 0, dy: 3 } });
    expect(toControlAct({ kind: "type", text: "x" }, background).kind).toBe("act");
    expect(toControlAct({ kind: "type", text: "x" }, { ...drive, mode: "guide" }).kind).toBe("refuse");
    expect(toControlAct({ kind: "press-element", element: 1 }, { ...drive, mode: "dry-run", elementPath: "0.1" }).kind).toBe("refuse");
  });

  it("normalizes key names", () => {
    expect(normalizeKeys(["cmd", "enter"], true)).toEqual({ key: "return", modifiers: ["cmd"] });
    expect(normalizeKeys(["meta", "r"], false)).toEqual({ key: "r", modifiers: ["win"] });
    expect(normalizeKeys(["meta", "r"], true)).toEqual({ key: "r", modifiers: ["cmd"] });
    expect(normalizeKeys(["hyper", "r"], true)).toBeNull();
    expect(normalizeKeys([], true)).toBeNull();
  });
});

describe("desktopPilotHost", () => {
  it("starts a control session and one task per run, and clicks only after announcing the pointer move", async () => {
    const { desktop, calls } = fakeDesktop();
    const store = memoryStore({ [PILOT_DISCLOSURE_KEY]: "1", [PILOT_KEYS.allowDrive]: "1" });
    const host = desktopPilotHost({ desktop, store, frames: fakeFrames(), events: new EventTarget(), still: () => false });
    host.syncRun(run("acting"));
    await host.observe({ frame: true });
    const result = await host.perform({ kind: "click", x: 640, y: 400, button: "left", count: 1 }, { mode: "drive", observationId: "obs-1" });
    expect(result).toEqual({ ok: true, message: "Confirmed.", changed: true });
    expect(desktop.startControl).toHaveBeenCalledTimes(1);
    expect(desktop.startControlTask).toHaveBeenCalledTimes(1);
    const names = calls.map(([name]) => name);
    expect(names.indexOf("pilotExpectPointer")).toBeLessThan(names.indexOf("controlAct"));
    expect(desktop.pilotExpectPointer).toHaveBeenCalledWith({ x: 640, y: 400, frame: { width: 1280, height: 800, displayId: "2" } });
    expect(desktop.controlAct).toHaveBeenCalledWith({ taskId: "task_1", observationId: "obs-1", action: "click", x: 5280, y: 900 });
    // The run ends: its task is finished.
    host.syncRun(run("done"));
    expect(desktop.finishControlTask).toHaveBeenCalledWith({ taskId: "task_1", status: "completed", summary: "Sent." });
    expect(desktop.pilotRunState).toHaveBeenNthCalledWith(1, { active: true, mode: "drive" });
    expect(desktop.pilotRunState).toHaveBeenLastCalledWith({ active: false, mode: "drive" });
  });

  it("refuses Drive unless it's allowed, and Background pointer moves without touching computer control", async () => {
    const { desktop } = fakeDesktop({ session: "controlling" });
    const host = desktopPilotHost({ desktop, store: accepted(), frames: fakeFrames(), events: new EventTarget() });
    await host.observe({ frame: true });
    const drive = await host.perform({ kind: "click", x: 1, y: 1, button: "left", count: 1 }, { mode: "drive", observationId: "obs-1" });
    expect(drive).toMatchObject({ ok: false, message: expect.stringMatching(/Allow Drive mode/) });
    const background = await host.perform({ kind: "click", x: 1, y: 1, button: "left", count: 1 }, { mode: "background", observationId: "obs-1" });
    expect(background).toMatchObject({ ok: false, message: expect.stringMatching(/never moves your pointer/) });
    expect(desktop.controlAct).not.toHaveBeenCalled();
    expect(desktop.pilotExpectPointer).not.toHaveBeenCalled();
    const element = await host.perform({ kind: "press-element", element: 1 }, { mode: "background", observationId: "obs-1", elementPath: "0.1" });
    expect(element.ok).toBe(true);
    expect(desktop.controlAct).toHaveBeenCalledWith(expect.objectContaining({ action: "press", path: "0.1" }));
  });

  it("reports a declined or refused action as not done", async () => {
    const { desktop } = fakeDesktop({ session: "controlling" });
    desktop.controlAct.mockRejectedValueOnce(new Error("You declined, so HANNAH didn't do it."));
    const host = desktopPilotHost({ desktop, store: accepted(), frames: fakeFrames(), events: new EventTarget() });
    await host.observe({});
    expect(await host.perform({ kind: "type", text: "hi" }, { mode: "background", observationId: "obs-1" })).toEqual({ ok: false, message: "You declined, so HANNAH didn't do it." });
  });

  it("opens running apps by focusing them, others through openApp, and links in HANNAH's browser", async () => {
    const { desktop } = fakeDesktop({ session: "controlling" });
    const host = desktopPilotHost({ desktop, store: accepted(), frames: fakeFrames(), events: new EventTarget() });
    expect(await host.perform({ kind: "open", target: "notepad" }, { mode: "background", observationId: "obs-1" })).toEqual({ ok: true, message: "Notepad is in front." });
    expect(await host.perform({ kind: "open", target: "Calculator" }, { mode: "background", observationId: "obs-1" })).toEqual({ ok: true, message: "Opened Calculator." });
    expect(await host.perform({ kind: "open", target: "https://example.com" }, { mode: "background", observationId: "obs-1" })).toEqual({ ok: true, message: "Opened Example." });
    expect((await host.perform({ kind: "open", target: "mailto:a@b.c" }, { mode: "background", observationId: "obs-1" })).ok).toBe(false);
  });

  it("sends no frame before the disclosure is accepted", async () => {
    const { desktop } = fakeDesktop({ session: "controlling" });
    const host = desktopPilotHost({ desktop, store: memoryStore(), frames: fakeFrames(), events: new EventTarget() });
    await expect(host.observe({ frame: true })).rejects.toThrow(/nothing was sent/);
    expect(desktop.pilotCapture).not.toHaveBeenCalled();
    // Accessibility alone is fine.
    await expect(host.observe({})).resolves.toMatchObject({ observationId: "obs-1" });
  });

  it("downscales frames, gates unchanged ones, and reports coordinates in frame pixels", async () => {
    const { desktop } = fakeDesktop({ session: "controlling" });
    const frames = fakeFrames(["same", "same", "new"]);
    const host = desktopPilotHost({ desktop, store: accepted(), frames, events: new EventTarget(), now: () => 9 });
    const first = await host.observe({ frame: true });
    expect(first.frame).toEqual({ base64: "SMALL", mediaType: "image/jpeg", width: 1280, height: 800, capturedAt: 5, changed: true });
    expect(frames.render).toHaveBeenCalledWith({ base64: "BIG", mediaType: "image/jpeg", width: 2560, height: 1600 }, { width: 1280, height: 800 }, []);
    expect(first.window?.frame).toEqual({ x: 128, y: 80, width: 640, height: 400 });
    expect(first.elements[0].frame).toEqual({ x: 256, y: 160, width: 64, height: 32 });
    expect((await host.observe({ frame: true })).frame?.changed).toBe(false);
    expect((await host.observe({ frame: true })).frame?.changed).toBe(true);
  });

  it("Private mode: masks everything but the app's window, and refuses when the window isn't visible", async () => {
    const store = memoryStore({ [PILOT_DISCLOSURE_KEY]: "1", [PILOT_KEYS.privateMode]: "1", [PILOT_KEYS.privateApp]: "Mail" });
    const visible = fakeDesktop({ session: "controlling" });
    const frames = fakeFrames();
    const host = desktopPilotHost({ desktop: visible.desktop, store, frames, events: new EventTarget() });
    await host.observe({ frame: true });
    expect(visible.desktop.observeScreen).toHaveBeenCalledWith({ taskId: "task_1", app: "Mail" });
    expect(frames.render.mock.calls[0][2]).toHaveLength(4);
    await expect(host.observe({ app: "Slack", frame: true })).rejects.toThrow(/shares only Mail/);

    for (const hidden of [
      observation({ window: { title: "Inbox", index: 0, frame: { x: 0, y: 0, width: 800, height: 600 } } }), // on the other display
      observation({ windows: [{ index: 0, title: "Inbox", minimized: true }] }),
      observation({ window: null }),
    ]) {
      const fake = fakeDesktop({ session: "controlling", observe: hidden });
      const hiddenFrames = fakeFrames();
      const other = desktopPilotHost({ desktop: fake.desktop, store, frames: hiddenFrames, events: new EventTarget() });
      await expect(other.observe({ frame: true })).rejects.toThrow(/isn't visible on this screen, so Pilot shares nothing/);
      expect(hiddenFrames.render).not.toHaveBeenCalled();
    }

    const noApp = desktopPilotHost({ desktop: visible.desktop, store: memoryStore({ [PILOT_DISCLOSURE_KEY]: "1", [PILOT_KEYS.privateMode]: "1" }), frames, events: new EventTarget() });
    await expect(noApp.observe({ frame: true })).rejects.toThrow(/no app is chosen/);
  });

  it("forwards Esc twice and push to talk from the main process, with the pointer in frame pixels", async () => {
    const { desktop } = fakeDesktop({ session: "controlling" });
    const events = new EventTarget();
    const host = desktopPilotHost({ desktop, store: accepted(), frames: fakeFrames(), events });
    await host.observe({ frame: true });
    const stop = vi.fn();
    const talk = vi.fn();
    const offStop = host.onStop(stop);
    host.onPushToTalk(talk);
    events.dispatchEvent(new CustomEvent(PILOT_STOP_EVENT, { detail: { reason: "esc-twice" } }));
    events.dispatchEvent(new CustomEvent(PILOT_PUSH_TO_TALK_EVENT, { detail: { phase: "up", pointer: { x: 2640, y: 450 }, displayId: "2" } }));
    events.dispatchEvent(new CustomEvent(PILOT_PUSH_TO_TALK_EVENT, { detail: { phase: "down", pointer: { x: 10, y: 10 }, displayId: "1" } }));
    expect(stop).toHaveBeenCalledTimes(1);
    expect(talk.mock.calls).toEqual([[{ phase: "up", pointer: { x: 640, y: 400 } }], [{ phase: "down" }]]);
    offStop();
    events.dispatchEvent(new CustomEvent(PILOT_STOP_EVENT));
    expect(stop).toHaveBeenCalledTimes(1);
  });

  it("confirm is a no when the pill can't be shown; overlay carries the frame it refers to", async () => {
    const { desktop } = fakeDesktop({ session: "controlling" });
    const host = desktopPilotHost({ desktop, store: accepted(), frames: fakeFrames(), events: new EventTarget(), still: () => true });
    await host.observe({ frame: true });
    expect(await host.confirm("Send the email", 5000)).toBe(true);
    expect(desktop.pilotConfirm).toHaveBeenCalledWith({ summary: "Send the email", countdownMs: 5000, displayId: "2" });
    desktop.pilotConfirm.mockRejectedValueOnce(new Error("gone"));
    expect(await host.confirm("Send", 5000)).toBe(false);
    host.overlay({ kind: "target", x: 1, y: 2, state: "acting" });
    expect(desktop.pilotOverlay).toHaveBeenCalledWith({ message: { kind: "target", x: 1, y: 2, state: "acting" }, frame: { width: 1280, height: 800, displayId: "2" }, still: true });
  });

  it("reads preferences with safe defaults", () => {
    expect(readPilotPrefs(memoryStore())).toMatchObject({ disclosureAccepted: false, allowDrive: false, defaultMode: "background", speakReplies: false, privateMode: false, privateApp: null, pushToTalk: "" });
    expect(readPilotPrefs(memoryStore({ [PILOT_KEYS.defaultMode]: "drive" })).defaultMode).toBe("background");
    expect(readPilotPrefs(memoryStore({ [PILOT_KEYS.defaultMode]: "drive", [PILOT_KEYS.allowDrive]: "1" })).defaultMode).toBe("drive");
    expect(readPilotPrefs(memoryStore({ [PILOT_KEYS.defaultMode]: "warp" })).defaultMode).toBe("background");
  });
});
