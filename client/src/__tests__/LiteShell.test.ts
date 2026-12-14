import { describe, expect, it, vi } from "vitest";
import { liteShell } from "../services/liteShell";
import { checkUpdateRequirement } from "../services/AppUpdates";

const bridge = (overrides: Record<string, unknown> = {}) => ({ version: "1.9.0", server: "https://hannah.example", shell: "windows-lite", openExternal: vi.fn(async () => true), ...overrides });

describe("liteShell", () => {
  it("finds the bridge HANNAH Lite adds to the page", () => {
    const scope = { __hannahLite: bridge() };
    expect(liteShell(scope)?.version).toBe("1.9.0");
  });

  it("is null in a browser, the Electron app and the phone apps", () => {
    expect(liteShell(undefined)).toBeNull();
    expect(liteShell({})).toBeNull();
  });

  it("ignores anything that isn't the shell's bridge", () => {
    expect(liteShell({ __hannahLite: "1.9.0" })).toBeNull();
    expect(liteShell({ __hannahLite: bridge({ shell: "electron" }) })).toBeNull();
    expect(liteShell({ __hannahLite: bridge({ version: 19 }) })).toBeNull();
    expect(liteShell({ __hannahLite: bridge({ openExternal: "https://evil.example" }) })).toBeNull();
  });
});

describe("checkUpdateRequirement for HANNAH Lite", () => {
  it("asks for the windows-lite package and downloads it from the HANNAH site", async () => {
    const fetchImpl = vi.fn(async (_input: RequestInfo | URL) => new Response(JSON.stringify({ version: "2.0.0", minVersion: "1.9.5", downloadUrl: "/download/windows-lite" }), { status: 200 }));
    const status = await checkUpdateRequirement("windows-lite", "1.9.0", { fetchImpl });
    expect(String(fetchImpl.mock.calls[0][0])).toMatch(/\/download\/windows-lite\/latest$/);
    expect(status?.requirement).toBe("required");
    expect(status?.installUrl).toMatch(/\/download\/windows-lite$/);
  });

  it("only offers an update between minVersion and the newest", async () => {
    const fetchImpl = vi.fn(async () => new Response(JSON.stringify({ version: "2.0.0", minVersion: "1.0.0", downloadUrl: "/download/windows-lite" }), { status: 200 }));
    expect((await checkUpdateRequirement("windows-lite", "1.9.0", { fetchImpl }))?.requirement).toBe("available");
  });
});
