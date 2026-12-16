import { describe, expect, it, vi } from "vitest";
import type { ControlStatus } from "../services/DesktopFiles";
import { controlChecks, mcpCheck, permissionHelp, plannerCheck, providerCheck, runPilotDoctor, whisperCheck, whisperUrlProblem, type ServerDoctor } from "../services/pilot/doctor";

const session = { state: "inactive" as const, startedAt: null, expiresAt: null, stopShortcut: "Esc" };
const status = (overrides: Partial<ControlStatus> = {}): ControlStatus => ({ platform: "darwin", available: true, reason: null, accessibility: true, screenRecording: true, frontmost: { name: "Notes" }, session, ...overrides });
const server = (overrides: Partial<ServerDoctor> = {}): ServerDoctor => ({
  providers: [{ id: "anthropic", label: "Anthropic", vision: true }],
  planner: { provider: { id: "anthropic", label: "Anthropic" }, model: "claude-haiku-4-5", vision: true, answered: true, latencyMs: 420, error: null },
  ...overrides,
});

describe("Pilot doctor", () => {
  it("names the exact settings page per platform", () => {
    expect(permissionHelp("darwin", "accessibility").url).toBe("x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility");
    expect(permissionHelp("darwin", "screen").page).toMatch(/Screen & System Audio Recording/);
    expect(permissionHelp("linux", "accessibility").how).toMatch(/toolkit-accessibility/);
    expect(permissionHelp("win32", "screen").how).toMatch(/doesn't ask/);
  });

  it("turns missing macOS permissions into fixes", () => {
    const checks = controlChecks(status({ accessibility: false, screenRecording: false, available: false, reason: "HANNAH needs Accessibility." }));
    expect(checks.map((check) => [check.id, check.status])).toEqual([["accessibility", "fail"], ["screen", "fail"], ["control", "fail"]]);
    expect(checks[0].fix).toMatch(/Privacy & Security → Accessibility/);
    expect(checks[1].settingsUrl).toMatch(/Privacy_ScreenCapture/);
    expect(controlChecks(status()).every((check) => check.status === "ok")).toBe(true);
    expect(controlChecks(status({ platform: "win32", accessibility: null, screenRecording: null })).map((check) => check.status)).toEqual(["skip", "skip", "ok"]);
  });

  it("lists providers by name only and wants one that sees images", () => {
    expect(providerCheck(server(), ["OpenAI"]).detail).toBe("Set up: Anthropic, OpenAI. Can see the screen: Anthropic.");
    expect(providerCheck(server({ providers: [{ id: "deepseek", label: "DeepSeek", vision: false }] }), null).status).toBe("warn");
    const none = providerCheck({ providers: [], planner: null }, null);
    expect(none.status).toBe("fail");
    expect(none.fix).toMatch(/Settings → Connection/);
  });

  it("reports whether the planner answered", () => {
    expect(plannerCheck(server()).status).toBe("ok");
    expect(plannerCheck(server({ planner: { ...server().planner!, answered: false, error: "401 Unauthorized" } })).detail).toMatch(/didn't answer: 401/);
    expect(plannerCheck(server({ planner: { ...server().planner!, vision: false } })).status).toBe("warn");
    expect(plannerCheck(null, "HTTP 404").fix).toMatch(/api\/pilot\/doctor/);
  });

  it("describes the MCP server", () => {
    const base = { enabled: true, state: "listening" as const, port: 8766, listeningPort: 8766, url: "http://127.0.0.1:8766/mcp", error: null, tokenSet: true, pageReady: true, configPath: "/x", tools: [] };
    expect(mcpCheck(base).status).toBe("ok");
    expect(mcpCheck({ ...base, enabled: false, state: "off" }).status).toBe("skip");
    expect(mcpCheck({ ...base, state: "error", error: "Ports 8766–8775 are all in use." }).status).toBe("fail");
    expect(mcpCheck({ ...base, pageReady: false }).status).toBe("warn");
  });

  it("accepts local Whisper only on loopback", async () => {
    expect(whisperUrlProblem("http://127.0.0.1:8080/inference")).toBeNull();
    expect(whisperUrlProblem("http://[::1]:8080")).toBeNull();
    expect(whisperUrlProblem("http://192.168.1.5:8080")).toMatch(/this computer/);
    expect(whisperUrlProblem("http://localhost.evil.example")).toMatch(/this computer/);
    expect(whisperUrlProblem("http://user:pw@127.0.0.1:8080")).toMatch(/password/);
    expect(whisperUrlProblem("file:///etc/passwd")).toMatch(/http/);
    const fetchImpl = vi.fn(async () => new Response("", { status: 404 }));
    expect((await whisperCheck("http://127.0.0.1:8080", fetchImpl as unknown as typeof fetch)).status).toBe("ok");
    expect(fetchImpl).toHaveBeenCalledWith("http://127.0.0.1:8080", expect.objectContaining({ redirect: "error" }));
    const remote = vi.fn();
    expect((await whisperCheck("http://10.0.0.2:8080", remote as unknown as typeof fetch)).status).toBe("fail");
    expect(remote).not.toHaveBeenCalled();
    expect((await whisperCheck("http://127.0.0.1:9", vi.fn(async () => { throw new TypeError("refused"); }) as unknown as typeof fetch)).status).toBe("fail");
    expect((await whisperCheck(null)).status).toBe("skip");
  });

  it("runs every check, never throws, and lists the fixes", async () => {
    const report = await runPilotDoctor({
      desktop: true,
      controlStatus: async () => status({ screenRecording: false }),
      engineRegistered: () => false,
      accountProviders: async () => { throw new Error("signed out"); },
      serverDoctor: async () => { throw new Error("HTTP 503"); },
      mcpStatus: async () => null,
      whisperUrl: null,
      now: () => 7,
    });
    expect(report.at).toBe(7);
    expect(report.ready).toBe(false);
    expect(report.checks.map((check) => check.id)).toEqual(["desktop", "accessibility", "screen", "control", "engine", "providers", "planner", "mcp", "whisper"]);
    expect(report.fixes.some((fix) => fix.startsWith("Screen recording:"))).toBe(true);
    expect(report.fixes.some((fix) => fix.startsWith("Pilot engine:"))).toBe(true);
    const web = await runPilotDoctor({ desktop: false, serverDoctor: async () => server() });
    expect(web.checks[0]).toMatchObject({ id: "desktop", status: "fail" });
    expect(web.checks.find((check) => check.id === "planner")?.status).toBe("ok");
  });
});
