import { describe, expect, it, vi } from "vitest";
import { checkForAppUpdate, checkUpdateRequirement, compareVersions, desktopPackage, isReleaseVersion, updateRequirement } from "../services/AppUpdates";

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

describe("updateRequirement", () => {
  it("requires an update below minVersion and only offers one between minVersion and the newest", () => {
    expect(updateRequirement("1.8.0", { version: "1.9.0", minVersion: "1.9.0" })).toBe("required");
    expect(updateRequirement("1.8.0", { version: "1.9.0", minVersion: "1.7.0" })).toBe("available");
    expect(updateRequirement("1.8.0", { version: "1.9.0", minVersion: "1.8.0" })).toBe("available");
    expect(updateRequirement("1.8.0", { version: "1.9.0" })).toBe("available");
    expect(updateRequirement("1.9.0-beta.1", { version: "1.9.0", minVersion: "1.9.0" })).toBe("required");
  });

  it("never blocks the current or a newer version", () => {
    expect(updateRequirement("1.9.0", { version: "1.9.0", minVersion: "1.9.0" })).toBe("none");
    expect(updateRequirement("2.0.0", { version: "1.9.0", minVersion: "1.9.0" })).toBe("none");
    // A floor above the newest release would ask for an update that doesn't exist.
    expect(updateRequirement("1.9.0", { version: "1.9.0", minVersion: "3.0.0" })).toBe("none");
  });

  it("never blocks a development build, an unknown version or a malformed answer", () => {
    for (const current of ["", "dev", "0.0.0", "0.0.0-dev", undefined, null]) {
      expect(updateRequirement(current, { version: "1.9.0", minVersion: "1.9.0" })).toBe("none");
    }
    expect(updateRequirement("1.8.0", null)).toBe("none");
    expect(updateRequirement("1.8.0", { version: "<script>", minVersion: "1.9.0" })).toBe("none");
    expect(updateRequirement("1.8.0", { version: "1.9.0", minVersion: "soon" })).toBe("available");
    expect(isReleaseVersion("1.9.0")).toBe(true);
    expect(isReleaseVersion("0.0.0")).toBe(false);
  });
});

describe("desktopPackage", () => {
  it("picks the download for this computer", () => {
    expect(desktopPackage("win32", "x64")).toBe("windows");
    expect(desktopPackage("darwin", "arm64")).toBe("macos-arm64");
    expect(desktopPackage("darwin", "x64")).toBe("macos-intel");
    expect(desktopPackage("linux", "x64")).toBe("linux-appimage");
    expect(desktopPackage("freebsd", "x64")).toBeNull();
    expect(desktopPackage(undefined)).toBeNull();
  });
});

describe("checkUpdateRequirement", () => {
  it("asks the package's newest release and reports a required update with its download", async () => {
    const fetchImpl = answer({ version: "1.9.0", minVersion: "1.9.0", notesUrl: "https://github.com/o/r/releases/tag/v1.9.0", downloadUrl: "/download/windows" });
    const status = await checkUpdateRequirement("windows", "1.8.0", { fetchImpl });
    expect(fetchImpl.mock.calls[0][0]).toMatch(/\/download\/windows\/latest$/);
    expect(status).toMatchObject({ requirement: "required", current: "1.8.0", version: "1.9.0", minVersion: "1.9.0", notesUrl: "https://github.com/o/r/releases/tag/v1.9.0" });
    expect(status?.installUrl).toMatch(/\/download\/windows$/);
  });

  it("asks the website's own server for the web version", async () => {
    const fetchImpl = answer({ version: "1.9.0", minVersion: "1.8.0" });
    expect((await checkUpdateRequirement("web", "1.7.0", { fetchImpl }))?.requirement).toBe("required");
    expect(fetchImpl.mock.calls[0][0]).toMatch(/\/api\/version$/);
    expect((await checkUpdateRequirement("web", "1.8.5", { fetchImpl }))).toMatchObject({ requirement: "available", installUrl: null });
  });

  it("gives no answer when the check fails, so nothing blocks", async () => {
    expect(await checkUpdateRequirement("android", "1.0.0", { fetchImpl: answer({ error: "No published release has this package yet." }, 404) })).toBeNull();
    expect(await checkUpdateRequirement("web", "1.0.0", { fetchImpl: answer({ error: "down" }, 503) })).toBeNull();
    expect(await checkUpdateRequirement("web", "1.0.0", { fetchImpl: vi.fn(async () => { throw new Error("offline"); }) })).toBeNull();
    expect(await checkUpdateRequirement("web", "1.0.0", { fetchImpl: vi.fn(async () => new Response("<html>", { status: 200 })) })).toBeNull();
    expect((await checkUpdateRequirement("web", "1.0.0", { fetchImpl: answer({}) }))?.requirement).toBe("none");
  });
});
