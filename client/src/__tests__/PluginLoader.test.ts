import { describe, expect, it } from "vitest";
import { compareVersions } from "../services/PluginLoader";

describe("plugin version checks", () => {
  it("compares versions number by number, not as text", () => {
    expect(compareVersions("1.10.0", "1.9.0")).toBe(1);
    expect(compareVersions("1.0.10", "1.0.3")).toBe(1);
    expect(compareVersions("2.0.0", "10.0.0")).toBe(-1);
    expect(compareVersions("1.9", "1.9.0")).toBe(0);
    expect(compareVersions("v1.9.0-beta", "1.9.0")).toBe(0);
  });
});
