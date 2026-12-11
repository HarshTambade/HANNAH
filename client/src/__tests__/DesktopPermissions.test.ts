import { beforeEach, describe, expect, it, vi } from "vitest";
import type { PermissionStatus } from "../services/DesktopFiles";

const state = vi.hoisted(() => ({ platform: "electron", plugin: {} as Record<string, unknown> }));
vi.mock("@capacitor/core", () => ({ Capacitor: { getPlatform: () => state.platform }, registerPlugin: () => state.plugin }));

const { describePermissions, getDesktopPermissionTools, permissionNote } = await import("../services/DesktopPermissions");

const base: PermissionStatus = { mode: "ask", modes: { ask: "Ask every time", "risky-only": "Ask for risky only" }, rules: [], autopilot: null, stopShortcut: "Ctrl+Alt+Shift+Escape" };

describe("desktop permissions for the model", () => {
  beforeEach(() => {
    state.platform = "electron";
    for (const key of Object.keys(state.plugin)) delete state.plugin[key];
  });

  it("says which mode is on, what always asks, and that autopilot is offered, not assumed", () => {
    const ask = describePermissions(base);
    expect(ask).toMatch(/Ask every time/);
    expect(ask).toMatch(/destructive commands \(rm -rf, sudo, git push --force, curl \| sh, disk tools\)/);
    expect(ask).toMatch(/desktop_autopilot_start/);
    const risky = describePermissions({ ...base, mode: "risky-only", rules: [{ id: "r", kind: "command", match: "prefix", command: "npm test", folderId: "f", folder: "app", addedAt: 1 }] });
    expect(risky).toMatch(/Ask for risky only: reading shared files, looking at the screen and browsing don't ask/);
    expect(risky).toMatch(/1 always-allow rule\./);
  });

  it("describes a running autopilot with its scope and time left, and how to end it", () => {
    const now = 1_000_000;
    const note = describePermissions({ ...base, autopilot: { state: "active", id: "a", task: "Fix the tests", folders: ["app"], apps: ["Visual Studio Code"], browser: false, servers: [], startedAt: now, expiresAt: now + 20 * 60_000, actions: 0, asked: 0, log: [], stopShortcut: "x" } }, now);
    expect(note).toMatch(/autopilot is on for “Fix the tests” for about 20 more minutes, covering folders app; apps Visual Studio Code/);
    expect(note).toMatch(/desktop_autopilot_finish/);
    const withServer = describePermissions({ ...base, autopilot: { state: "active", id: "a", task: "Triage", folders: [], apps: [], browser: false, servers: ["GitHub"], startedAt: now, expiresAt: now + 60_000, actions: 0, asked: 0, log: [], stopShortcut: "x" } }, now);
    expect(withServer).toMatch(/the user's MCP servers GitHub/);
    // An autopilot past its time isn't described as on.
    expect(describePermissions({ ...base, autopilot: { state: "active", id: "a", task: "Old", folders: [], apps: [], browser: true, servers: [], startedAt: 0, expiresAt: now - 1, actions: 0, asked: 0, log: [], stopShortcut: "x" } }, now)).toMatch(/Ask every time/);
  });

  it("the note comes from the plugin, only when desktop tools are in play, and never holds up a turn", async () => {
    state.plugin.permissionStatus = vi.fn(async () => ({ ...base, mode: "risky-only" }));
    expect(await permissionNote(["web_search"])).toBe("");
    expect(await permissionNote(["desktop_run_command"])).toMatch(/Ask for risky only/);
    state.plugin.permissionStatus = vi.fn(async () => { throw new Error("no plugin"); });
    expect(await permissionNote(["browser_open"])).toBe("");
    state.platform = "web";
    expect(await permissionNote(["desktop_run_command"])).toBe("");
  });

  it("autopilot tools exist only in the desktop app; starting asks the user, and passes only the scope the model named", async () => {
    const tools = getDesktopPermissionTools();
    expect(tools.map((tool) => tool.name)).toEqual(["desktop_autopilot_start", "desktop_autopilot_finish"]);
    expect(tools[0].asksUser).toBe(true);
    expect(tools.every((tool) => tool.description.length <= 1000)).toBe(true);
    const startAutopilot = vi.fn(async (options: Record<string, unknown>) => ({ state: "active", id: "a", task: options.task, folders: options.folders, apps: options.apps, browser: options.browser, servers: [], startedAt: 0, expiresAt: 30 * 60_000, actions: 0, asked: 0, log: [], stopShortcut: "x" }));
    const stopAutopilot = vi.fn(async () => ({ stopped: true, autopilot: null }));
    Object.assign(state.plugin, { startAutopilot, stopAutopilot });
    const started = await tools[0].execute({ task: "Fix the tests", folders: ["app"], apps: "Visual Studio Code, Terminal", minutes: 45 }) as { started: boolean; apps: string[] };
    expect(startAutopilot).toHaveBeenCalledWith({ task: "Fix the tests", folders: ["app"], apps: ["Visual Studio Code", "Terminal"], browser: false, servers: [], minutes: 45 });
    // The user's MCP servers are part of the one autopilot's scope only when the model names them.
    await tools[0].execute({ task: "Triage issues", servers: ["GitHub"] });
    expect(startAutopilot).toHaveBeenLastCalledWith({ task: "Triage issues", folders: [], apps: [], browser: false, servers: ["GitHub"], minutes: undefined });
    expect(started.started).toBe(true);
    await tools[1].execute({});
    expect(stopAutopilot).toHaveBeenCalledWith({ reason: "finished" });
    state.platform = "web";
    expect(getDesktopPermissionTools()).toEqual([]);
  });

  it("asking HANNAH to work without asking brings the autopilot tools", async () => {
    const { selectToolsForRequest } = await import("../services/AgentRouter");
    const tools = getDesktopPermissionTools();
    const others = Array.from({ length: 30 }, (_, index) => ({ ...tools[1], name: `other_tool_${index}` }));
    for (const request of ["Fix the failing tests in my project without asking me each time", "Take over my computer and clean up the downloads", "Use autopilot to tidy the docs"]) {
      expect(selectToolsForRequest([...tools, ...others], request).map((tool) => tool.name)).toContain("desktop_autopilot_start");
    }
  });
});
