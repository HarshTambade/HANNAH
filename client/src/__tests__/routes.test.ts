import { describe, expect, it } from "vitest";
import { APP_ROUTE_PATHS, LANDING_TAB_PATHS, landingTabForLocation, legacyHashRedirect, pathForLandingTab, pathForScreen, ROUTE_PATHS, ROUTE_TITLES, screenForLocation } from "../routes";

const at = (pathname: string, hash = "", search = "") => ({ pathname, hash, search });

describe("routes", () => {
  it("maps real paths to screens, with or without a trailing slash", () => {
    expect(screenForLocation(at("/"))).toBe("landing");
    expect(screenForLocation(at("/index.html"))).toBe("landing");
    expect(screenForLocation(at("/chat"))).toBe("conversation");
    expect(screenForLocation(at("/models/"))).toBe("models");
    expect(screenForLocation(at("/models/index.html"))).toBe("models");
    expect(screenForLocation(at("/memory"))).toBe("accountability");
    expect(screenForLocation(at("/marketplace"))).toBe("marketplace");
  });

  it("keeps landing-page anchors on the landing page", () => {
    expect(screenForLocation(at("/", "#privacy"))).toBe("landing");
    expect(screenForLocation(at("/", "#faq"))).toBe("landing");
  });

  it("serves each website page from the landing screen at its own address", () => {
    expect(screenForLocation(at("/features"))).toBe("landing");
    expect(screenForLocation(at("/faq/"))).toBe("landing");
    expect(landingTabForLocation(at("/robots-and-devices"))).toBe("hardware");
    expect(landingTabForLocation(at("/hannah-os"))).toBe("os");
    expect(landingTabForLocation(at("/downloads/index.html"))).toBe("download");
    expect(landingTabForLocation(at("/"))).toBe("home");
    expect(landingTabForLocation(at("/chat"))).toBe("home");
    expect(pathForLandingTab("privacy", "/app/")).toBe("/app/privacy");
    expect(landingTabForLocation(at("/app/privacy"), "/app/")).toBe("privacy");
    // No website page shadows an app screen or the server's /download/ links.
    const appPaths = new Set(Object.values(ROUTE_PATHS));
    for (const path of Object.values(LANDING_TAB_PATHS)) {
      if (path !== "/") expect(appPaths.has(path), path).toBe(false);
      expect(path.startsWith("/download/")).toBe(false);
    }
  });

  it("understands old #/ links and redirects them", () => {
    expect(screenForLocation(at("/", "#/models"))).toBe("models");
    expect(legacyHashRedirect(at("/", "#/settings", "?ref=mail"))).toBe("/settings?ref=mail");
    expect(legacyHashRedirect(at("/", "#privacy"))).toBeNull();
    expect(legacyHashRedirect(at("/", "#/nowhere"))).toBeNull();
  });

  it("reports unknown paths as not found", () => {
    expect(screenForLocation(at("/nope"))).toBe("not-found");
    expect(screenForLocation(at("/chat/extra"))).toBe("not-found");
  });

  it("supports a deployment base path", () => {
    expect(pathForScreen("models", "/app/")).toBe("/app/models");
    expect(pathForScreen("landing", "/app/")).toBe("/app/");
    expect(screenForLocation(at("/app/models"), "/app/")).toBe("models");
    expect(screenForLocation(at("/app/"), "/app/")).toBe("landing");
  });

  it("serves the companion window at /companion, outside the signed-in app screens", () => {
    expect(screenForLocation(at("/companion"))).toBe("companion-window");
    expect(screenForLocation(at("/companion/", "", "?desktop=1"))).toBe("companion-window");
    expect(screenForLocation(at("/app/companion"), "/app/")).toBe("companion-window");
    expect(pathForScreen("companion-window", "/app/")).toBe("/app/companion");
    expect(ROUTE_TITLES["companion-window"]).toBe("Companion · HANNAH");
    // /dashboard stays the Dashboard ("companion" is its historical screen id).
    expect(screenForLocation(at("/dashboard"))).toBe("companion");
    // Its hash commands for the desktop window are not legacy "#/" routes.
    expect(legacyHashRedirect(at("/companion", "#companion-hide-1"))).toBeNull();
  });

  it("gives every screen a title and every app path a built page", () => {
    expect(APP_ROUTE_PATHS).toEqual(["/chat", "/dashboard", "/agents", "/models", "/memory", "/automations", "/settings", "/integrations", "/marketplace", "/actions", "/robotics", "/robot-os", "/devices", "/system", "/bots", "/computers", "/routines", "/skills", "/vault", "/teams", "/artifacts", "/activity", "/email-security", "/pilot", "/companion"]);
    for (const title of Object.values(ROUTE_TITLES)) expect(title).toMatch(/HANNAH/);
  });
});
