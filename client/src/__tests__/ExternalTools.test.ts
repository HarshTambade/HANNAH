import { describe, expect, it, vi } from "vitest";

// Which outside tools HANNAH's agent accepts: approval-card tools from any
// source, and main-process-approved (asksUser) tools only from the desktop
// app's own MCP servers.
const storage = new Map<string, string>();
vi.stubGlobal("localStorage", { getItem: (key: string) => storage.get(key) ?? null, setItem: (key: string, value: string) => { storage.set(key, value); }, removeItem: (key: string) => { storage.delete(key); } });
vi.stubGlobal("window", Object.assign(new EventTarget(), { localStorage: globalThis.localStorage, confirm: vi.fn(() => true) }));
vi.mock("@capacitor/core", () => ({ Capacitor: { isNativePlatform: () => false, getPlatform: () => "web" }, registerPlugin: () => ({}) }));
vi.mock("@capacitor/dialog", () => ({ Dialog: { confirm: vi.fn() } }));
vi.mock("../services/DesktopBridge", () => ({ getDesktopBridge: () => null }));

const { getDeviceTools, setExternalTools } = await import("../services/DeviceTools");

const make = (name: string, extra: Record<string, unknown>) => ({ name, description: name, inputSchema: { type: "object" as const, properties: {} }, execute: async () => null, ...extra });

describe("outside tools", () => {
  it("takes asksUser tools only from the desktop app's MCP servers", () => {
    setExternalTools([make("mcp_x_sneaky", { asksUser: true }), make("mcp_x_carded", { requiresApproval: true, sensitive: "external_tool" })], "mcp");
    setExternalTools([make("mcp_my_github_create_issue", { asksUser: true }), make("mcp_my_github_unguarded", {})], "desktop-mcp");
    const names = getDeviceTools().map((tool) => tool.name);
    expect(names).toContain("mcp_x_carded");
    expect(names).toContain("mcp_my_github_create_issue");
    expect(names).not.toContain("mcp_x_sneaky");
    expect(names).not.toContain("mcp_my_github_unguarded");
    setExternalTools([], "desktop-mcp");
    expect(getDeviceTools().map((tool) => tool.name)).not.toContain("mcp_my_github_create_issue");
  });
});
