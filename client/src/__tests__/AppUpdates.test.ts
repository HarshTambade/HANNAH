import { describe, expect, it, vi } from "vitest";
import { checkForAppUpdate, compareVersions } from "../services/AppUpdates";

const answer = (body: unknown, status = 200) => vi.fn(async () => new Response(JSON.stringify(body), { status }));

describe("compareVersions", () => {
  it("compares numerically, part by part", () => {
    expect(compareVersions("1.10.0", "1.9.3")).toBe(1);
    expect(compareVersions("v1.8.0", "1.8.0")).toBe(0);
    expect(compareVersions("1.8", "1.8.1")).toBe(-1);
    expect(compareVersions("2.0.0-beta.1", "2.0.0")).toBe(-1);
  });
});

describe("checkForAppUpdate", () => {
  it("offers a newer Android release with its download on the HANNAH site", async () => {
    const fetchImpl = answer({ version: "1.9.0", notesUrl: "https://github.com/o/r/releases/tag/v1.9.0", downloadUrl: "/download/android" });
    const update = await checkForAppUpdate("android", "1.8.0", { fetchImpl });
    expect(update?.version).toBe("1.9.0");
    expect(update?.installUrl).toMatch(/\/download\/android$/);
    expect(update?.notesUrl).toBe("https://github.com/o/r/releases/tag/v1.9.0");
  });

  it("says nothing when this version is current or newer", async () => {
    expect(await checkForAppUpdate("android", "1.9.0", { fetchImpl: answer({ version: "1.9.0", downloadUrl: "/download/android" }) })).toBeNull();
    expect(await checkForAppUpdate("android", "2.0.0", { fetchImpl: answer({ version: "1.9.0" }) })).toBeNull();
  });

  it("says nothing when the check fails or the answer is malformed", async () => {
    expect(await checkForAppUpdate("android", "1.8.0", { fetchImpl: answer({ error: "x" }, 503) })).toBeNull();
    expect(await checkForAppUpdate("android", "1.8.0", { fetchImpl: vi.fn(async () => { throw new Error("offline"); }) })).toBeNull();
    expect(await checkForAppUpdate("android", "1.8.0", { fetchImpl: answer({ version: "<script>" }) })).toBeNull();
  });

  it("never links outside the web: a hostile notes or download address is dropped", async () => {
    const update = await checkForAppUpdate("android", "1.8.0", { fetchImpl: answer({ version: "1.9.0", notesUrl: "javascript:alert(1)", downloadUrl: "javascript:alert(1)" }) });
    expect(update?.notesUrl).toBeNull();
    expect(update?.installUrl).toBeNull();
  });

  it("sends iPhones to the App Store link the build names, or to no link at all", async () => {
    const fetchImpl = answer({ version: "1.9.0", downloadUrl: null });
    expect((await checkForAppUpdate("ios", "1.8.0", { fetchImpl, iosStoreUrl: "https://apps.apple.com/app/id1" }))?.installUrl).toBe("https://apps.apple.com/app/id1");
    expect((await checkForAppUpdate("ios", "1.8.0", { fetchImpl, iosStoreUrl: "" }))?.installUrl).toBeNull();
  });
});
