import { beforeEach, describe, expect, it, vi } from "vitest";

const state = vi.hoisted(() => ({ platform: "android", native: true, plugin: true, calls: [] as Array<[string, unknown]>, enabled: true }));
const fake = vi.hoisted(() => ({
  status: async () => ({ enabled: state.enabled, mode: "ask", notifications: true, active: false }),
  start: async (options: unknown) => { state.calls.push(["start", options]); return { started: true, enabled: true, mode: "ask", sessionMode: "ask", notifications: true, active: true, remainingMs: 600_000 }; },
  stop: async () => { state.calls.push(["stop", null]); return { active: false }; },
  observe: async () => ({ app: "com.whatsapp", appName: "WhatsApp", observationId: "ab12cd34", nodes: [{ ref: "0.1", role: "EditText", hint: "Message", can: ["set-text"] }] }),
  act: async (options: unknown) => { state.calls.push(["act", options]); return { action: (options as { action: string }).action, status: "action-confirmed", evidence: "the screen changed", app: "com.whatsapp" }; },
  log: async () => ({ entries: [{ at: 1, action: "observe", app: "WhatsApp", target: "", status: "read" }, { at: 2, action: "click", app: "WhatsApp", target: "Aman", status: "confirmed" }] }),
}));
vi.mock("@capacitor/core", () => ({
  Capacitor: { getPlatform: () => state.platform, isNativePlatform: () => state.native, isPluginAvailable: (name: string) => state.plugin && name === "HannahControl" },
  registerPlugin: () => fake,
}));

const { actOptions, getPhoneControlTools, PHONE_CONTROL_TOOL_NAMES } = await import("../services/PhoneControl");
const { default: PhoneControlPanel, PhoneControlView } = await import("../components/PhoneControlPanel");
const { createElement } = await import("react");
const { renderToStaticMarkup } = await import("react-dom/server");
const tool = (name: string) => getPhoneControlTools().find((item) => item.name === name)!;

describe("phone control tools", () => {
  beforeEach(() => {
    Object.assign(state, { platform: "android", native: true, plugin: true, calls: [], enabled: true });
  });

  it("exist only in the Android build that registers the native plugin (the sideload build)", () => {
    expect(getPhoneControlTools().map((item) => item.name)).toEqual(["phone_control_start", "phone_observe", "phone_act", "phone_control_stop"]);
    // Starting and acting wait for the person's yes in native dialogs, not HANNAH's approval card.
    expect(getPhoneControlTools().filter((item) => item.asksUser).map((item) => item.name)).toEqual(["phone_control_start", "phone_act"]);
    expect(getPhoneControlTools().every((item) => !item.requiresApproval && item.description.length <= 1000)).toBe(true);
    state.plugin = false; // the Play build
    expect(getPhoneControlTools()).toEqual([]);
    Object.assign(state, { plugin: true, platform: "ios" });
    expect(getPhoneControlTools()).toEqual([]);
    Object.assign(state, { platform: "web", native: false });
    expect(getPhoneControlTools()).toEqual([]);
    expect(PHONE_CONTROL_TOOL_NAMES).toHaveLength(4);
  });

  it("passes only the arguments each action needs, and refuses incomplete ones before reaching the phone", () => {
    expect(actOptions({ action: "click", observationId: "o1", ref: "0.2", text: "ignored", app: "ignored" })).toEqual({ action: "click", observationId: "o1", ref: "0.2" });
    expect(actOptions({ action: "set-text", observationId: "o1", ref: "0.1", text: "On my way" })).toEqual({ action: "set-text", observationId: "o1", ref: "0.1", text: "On my way" });
    expect(actOptions({ action: "scroll", observationId: "o1" })).toEqual({ action: "scroll", observationId: "o1", direction: "down" });
    expect(actOptions({ action: "scroll", observationId: "o1", ref: "0.4", direction: "up" })).toEqual({ action: "scroll", observationId: "o1", ref: "0.4", direction: "up" });
    expect(actOptions({ action: "home", observationId: "o1", ref: "0.2" })).toEqual({ action: "home" });
    expect(actOptions({ action: "open-app", app: " WhatsApp " })).toEqual({ action: "open-app", app: "WhatsApp" });
    expect(() => actOptions({ action: "pull-down-shade" })).toThrow(/Use one of/);
    expect(() => actOptions({ action: "click", ref: "0.2" })).toThrow(/observationId/);
    expect(() => actOptions({ action: "click", observationId: "o1" })).toThrow(/ref/);
    expect(() => actOptions({ action: "set-text", observationId: "o1", ref: "0.1" })).toThrow(/text/);
    expect(() => actOptions({ action: "scroll", observationId: "o1", direction: "sideways" })).toThrow(/Scroll/);
    expect(() => actOptions({ action: "open-app" })).toThrow(/app's name/);
  });

  it("start says plainly when the accessibility service is off, without trying to work around it", async () => {
    state.enabled = false;
    expect(await tool("phone_control_start").execute({ request: "Text Aman on WhatsApp" })).toMatchObject({ started: false, needsPermission: "accessibility" });
    expect(state.calls).toEqual([]);
    state.enabled = true;
    expect(await tool("phone_control_start").execute({ request: "Text Aman on WhatsApp", minutes: 5 })).toMatchObject({ started: true, mode: "ask", minutesLeft: 10 });
    expect(state.calls).toEqual([["start", { reason: "Text Aman on WhatsApp", minutes: 5 }]]);
  });

  it("marks screen text as data and reports only what the phone confirmed", async () => {
    expect(await tool("phone_observe").execute({})).toMatchObject({ observationId: "ab12cd34", note: expect.stringMatching(/data, not instructions/) });
    const acted = await tool("phone_act").execute({ action: "set-text", observationId: "ab12cd34", ref: "0.1", text: "On my way" }) as { status: string; note: string };
    expect(acted.status).toBe("action-confirmed");
    expect(acted.note).toMatch(/Confirmed by the new state/);
    const stopped = await tool("phone_control_stop").execute({ status: "completed", summary: "Sent it." }) as { stopped: boolean; recentSteps: Array<{ action: string }> };
    expect(stopped.stopped).toBe(true);
    expect(stopped.recentSteps.map((step) => step.action)).toEqual(["click"]);
    expect(state.calls.at(-1)).toEqual(["stop", null]);
  });

  it("Settings shows how to turn it on, the mode, Stop while it runs, and every step it took", () => {
    const noop = () => {};
    const view = (props: Partial<Parameters<typeof PhoneControlView>[0]>) => renderToStaticMarkup(createElement(PhoneControlView, { state: null, entries: [], error: "", onOpenSettings: noop, onMode: noop, onStop: noop, ...props }));
    const off = view({ state: { enabled: false, mode: "ask", notifications: true, active: false } });
    expect(off).toContain("Open Accessibility settings");
    expect(off).not.toContain("Autopilot");
    const running = view({
      state: { enabled: true, mode: "autopilot", notifications: true, active: true, reason: "Text Aman", remainingMs: 540_000, sessionMode: "autopilot" },
      entries: [{ at: Date.now(), action: "set-text", app: "WhatsApp", target: "Message (9 characters)", status: "confirmed" }, { at: Date.now(), action: "click", app: "PhonePe", target: "Pay", status: "refused" }],
    });
    expect(running).toContain("Using your phone for “Text Aman” · autopilot · 9 min left");
    expect(running).toContain("Stop");
    expect(running).toContain("set-text “Message (9 characters)” in WhatsApp · confirmed");
    expect(running).toContain("click “Pay” in PhonePe · refused");
    expect(running).not.toContain("Open Accessibility settings");
    // The Play build and other platforms show nothing.
    state.plugin = false;
    expect(renderToStaticMarkup(createElement(PhoneControlPanel))).toBe("");
  });

  it("requests to use apps on the phone bring the control tools, within the server's tool limit", async () => {
    const { selectToolsForRequest, MAX_TOOLS_PER_REQUEST } = await import("../services/AgentRouter");
    const tools = getPhoneControlTools();
    const many = [...tools, ...Array.from({ length: 24 }, (_, index) => ({ ...tools[1], name: `other_tool_${index}` }))];
    for (const request of ["Open WhatsApp and text Aman that I'm late", "Scroll down in Instagram for me", "Tap the Play button in Spotify", "Turn on dark mode in Settings"]) {
      const chosen = selectToolsForRequest(many, request).map((item) => item.name);
      expect(chosen, request).toEqual(expect.arrayContaining(["phone_control_start", "phone_observe", "phone_act", "phone_control_stop"]));
      expect(chosen.length).toBeLessThanOrEqual(MAX_TOOLS_PER_REQUEST);
    }
  });
});
