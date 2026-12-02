import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import SettingsIndex from "../components/settings/SettingsIndex";
import { focusSection, onTargetClick } from "../components/settings/navigation";
import { ROUTE_PATHS } from "../routes";
import {
  filterSettings, hannahOSUnavailable, OS_ASKS, resolveSettings, SETTINGS_ANCHORS, SETTINGS_SECTIONS, targetHref, UNAVAILABLE,
  type SettingsEnvironment, type SettingsTarget,
} from "../services/settingsMap";

const here = path.dirname(fileURLToPath(import.meta.url));
const catalogDir = path.resolve(here, "../../../hannah-os/platform/hannah_os/catalog");
const settingsPageSource = readFileSync(path.resolve(here, "../components/SettingsPage.tsx"), "utf8");

/** Broker action ids copied from hannah-os/platform/hannah_os/catalog (network, bluetooth, audio, display, power, users, updates, recovery, system, security, apps, devices, services). */
const CATALOG_ACTION_IDS = [
  "network.status", "wifi.scan", "wifi.connect", "wifi.disconnect", "network.connections", "network.up", "network.down", "network.set_dns", "network.set_static_ip", "network.set_dhcp", "network.hotspot",
  "bluetooth.devices", "bluetooth.power", "bluetooth.pair", "bluetooth.remove",
  "audio.status", "audio.set_volume",
  "display.list", "display.brightness",
  "power.status", "power.suspend", "power.reboot", "power.poweroff",
  "users.list", "users.create", "users.delete", "users.set_groups",
  "updates.check", "updates.status", "updates.apply",
  "recovery.status", "recovery.rollback", "recovery.factory_reset",
  "system.summary", "thermal.status", "disk.usage", "time.status", "hostname.set",
  "security.events",
  "apps.list", "apps.search", "apps.install", "apps.remove", "apps.update",
  "devices.list",
  "service.status", "service.failed", "service.logs",
];

const SPEC_SECTIONS = [
  "Appearance", "Personalization", "Accounts", "Privacy", "Security", "Network", "Bluetooth", "Audio", "Display", "Power", "Storage", "Applications",
  "AI Models", "AI Agents", "Memory", "Voice", "Companion Character", "Device Management", "Notifications", "Updates", "Developer Options", "Recovery and Diagnostics",
];

function allEnvironments(): SettingsEnvironment[] {
  const out: SettingsEnvironment[] = [];
  const bools = [false, true];
  for (const desktopApp of bools) for (const hannahOS of ["absent", "checking", "service-down", "up"] as const) for (const signedIn of bools)
    for (const devBuild of bools) for (const notifications of bools) for (const companionCharacter of bools)
      out.push({ desktopApp, hannahOS, signedIn, devBuild, notifications, companionCharacter });
  return out;
}

const web: SettingsEnvironment = { desktopApp: false, hannahOS: "absent", signedIn: false, devBuild: false, notifications: true, companionCharacter: false };
const os: SettingsEnvironment = { ...web, desktopApp: true, hannahOS: "up" };
const OS_ONLY = ["network", "bluetooth", "audio", "display", "power", "applications"] as const;

const targetsOf = (env: SettingsEnvironment): SettingsTarget[] => resolveSettings(env).flatMap((entry) => (entry.available ? [entry.target, ...entry.also] : []));

describe("settings map", () => {
  it("has the specification's 22 sections, each id exactly once, in order", () => {
    expect(SETTINGS_SECTIONS).toHaveLength(22);
    expect(SETTINGS_SECTIONS.map((entry) => entry.title)).toEqual(SPEC_SECTIONS);
    const ids = SETTINGS_SECTIONS.map((entry) => entry.id);
    for (const id of ids) expect(ids.filter((other) => other === id)).toHaveLength(1);
    for (const env of [web, os]) expect(resolveSettings(env).map((entry) => entry.id)).toEqual(ids);
  });

  it("gives every section a target or a reason in every environment", () => {
    const environments = allEnvironments();
    expect(environments).toHaveLength(2 * 4 * 2 * 2 * 2 * 2);
    for (const env of environments) {
      for (const entry of resolveSettings(env)) {
        if (entry.available) {
          expect(entry.target, `${entry.id} in ${JSON.stringify(env)}`).toBeTruthy();
          expect(entry.target.label.length).toBeGreaterThan(0);
        } else {
          expect(entry.unavailable.trim().length, `${entry.id} in ${JSON.stringify(env)}`).toBeGreaterThan(10);
        }
      }
    }
  });

  it("makes OS-only sections unavailable off HANNAH OS, with the reason why", () => {
    for (const env of allEnvironments().filter((item) => item.hannahOS !== "up")) {
      const entries = resolveSettings(env);
      for (const id of OS_ONLY) {
        const entry = entries.find((item) => item.id === id)!;
        expect(entry.available, `${id} in ${JSON.stringify(env)}`).toBe(false);
        if (!entry.available) expect(entry.unavailable).toBe(hannahOSUnavailable(env));
      }
      // No HANNAH OS request is offered anywhere when the service isn't up.
      expect(targetsOf(env).some((target) => target.kind === "ask")).toBe(false);
    }
    expect(hannahOSUnavailable(web)).toBe(UNAVAILABLE.notDesktop);
    expect(hannahOSUnavailable({ ...web, desktopApp: true })).toBe(UNAVAILABLE.notHannahOS);
    expect(hannahOSUnavailable({ ...os, hannahOS: "service-down" })).toBe(UNAVAILABLE.serviceDown);
    expect(hannahOSUnavailable({ ...os, hannahOS: "checking" })).toBe(UNAVAILABLE.checking);
  });

  it("sends OS changes to This computer's Ask on HANNAH OS (network, bluetooth, audio, display, power, users, updates, recovery)", () => {
    const entries = resolveSettings(os);
    const asks = (id: string) => {
      const entry = entries.find((item) => item.id === id)!;
      return entry.available ? [entry.target, ...entry.also].filter((target) => target.kind === "ask") : [];
    };
    for (const id of [...OS_ONLY, "updates", "recovery-diagnostics", "accounts"]) expect(asks(id).length, id).toBeGreaterThan(0);
    expect(asks("accounts")[0]).toEqual(OS_ASKS.users);
    expect(asks("recovery-diagnostics")[0]).toEqual(OS_ASKS.recovery);
  });

  it("asks only about broker actions that exist in hannah_os/catalog", () => {
    const catalog = readdirSync(catalogDir).filter((name) => name.endsWith(".py")).map((name) => readFileSync(path.join(catalogDir, name), "utf8")).join("\n");
    for (const id of CATALOG_ACTION_IDS) expect(catalog, id).toContain(`id="${id}"`);
    const used = new Set(Object.values(OS_ASKS).flatMap((target) => (target.kind === "ask" ? [...target.actions] : [])));
    for (const env of allEnvironments()) for (const target of targetsOf(env)) if (target.kind === "ask") target.actions.forEach((id) => used.add(id));
    expect(used.size).toBeGreaterThan(10);
    for (const id of used) expect(CATALOG_ACTION_IDS, id).toContain(id);
  });

  it("points only at real places: Settings sections that exist and app screens that have routes", () => {
    const anchors = new Map(Object.entries(SETTINGS_ANCHORS).map(([key, value]) => [value, key]));
    for (const env of allEnvironments()) {
      for (const target of targetsOf(env)) {
        if (target.kind === "screen") expect(ROUTE_PATHS[target.screen], target.screen).toBeTruthy();
        if (target.kind === "section") {
          const key = anchors.get(target.anchor);
          expect(key, target.anchor).toBeTruthy();
          // The companion's section comes with CompanionSettings; until then the map never points at it (companionCharacter is false).
          if (target.anchor !== SETTINGS_ANCHORS.companion) expect(settingsPageSource, target.anchor).toContain(`id={SETTINGS_ANCHORS.${key}}`);
        }
      }
    }
  });

  it("shows the companion character as not in this build until it is", () => {
    const entry = resolveSettings(os).find((item) => item.id === "companion-character")!;
    expect(entry.available).toBe(false);
    if (!entry.available) expect(entry.unavailable).toBe(UNAVAILABLE.notInBuild);
    expect(resolveSettings({ ...os, companionCharacter: true }).find((item) => item.id === "companion-character")!.available).toBe(true);
  });

  it("needs sign-in for devices off HANNAH OS, and offers connected hardware on it", () => {
    const off = resolveSettings(web).find((item) => item.id === "device-management")!;
    expect(off.available ? null : off.unavailable).toBe(UNAVAILABLE.notSignedIn);
    const on = resolveSettings(os).find((item) => item.id === "device-management")!;
    expect(on.available && on.target).toEqual(OS_ASKS.devices);
  });

  it("filters by title, description and keywords", () => {
    expect(filterSettings(SETTINGS_SECTIONS, "wifi").map((entry) => entry.id)).toEqual(["network"]);
    expect(filterSettings(SETTINGS_SECTIONS, "  ").length).toBe(22);
    expect(filterSettings(SETTINGS_SECTIONS, "battery").map((entry) => entry.id)).toEqual(["power"]);
    expect(filterSettings(SETTINGS_SECTIONS, "zzz-nothing")).toEqual([]);
  });

  it("builds addresses SystemPage's takeAskRequest reads", () => {
    const paths = { screen: (name: keyof typeof ROUTE_PATHS) => ROUTE_PATHS[name] };
    expect(targetHref(OS_ASKS.network, paths)).toBe(`/system?ask=1&q=${encodeURIComponent(OS_ASKS.network.kind === "ask" ? OS_ASKS.network.prompt : "")}`);
    expect(targetHref({ kind: "section", anchor: "settings-voice", label: "Voice" }, paths)).toBe("/settings#settings-voice");
    expect(targetHref({ kind: "screen", screen: "models", label: "Models" }, paths)).toBe("/models");
  });

  it("renders the index with unavailable entries disabled and their reason", () => {
    const html = renderToStaticMarkup(createElement(SettingsIndex, { env: web }));
    expect(html).toContain('aria-label="Search settings"');
    expect(html).toMatch(/data-settings-id="network" aria-disabled="true"/);
    expect(html).toContain(UNAVAILABLE.notDesktop.replace(/'/g, "&#x27;"));
    expect(html).not.toContain("Ask HANNAH OS");
    const onOS = renderToStaticMarkup(createElement(SettingsIndex, { env: os }));
    expect(onOS).toContain("/system?ask=1&amp;q=");
    expect(onOS).not.toMatch(/data-settings-id="network" aria-disabled/);
    for (const title of SPEC_SECTIONS) expect(onOS).toContain(`>${title}<`);
  });
});

describe("settings map: clicking a target in the app (stubbed window, no browser)", () => {
  function stubBrowser(pathname: string) {
    const location = { pathname, search: "", hash: "" };
    const events: string[] = [];
    const history = {
      state: null,
      pushState: vi.fn((_state: unknown, _title: string, href: string) => {
        const url = new URL(href, "http://app.test");
        Object.assign(location, { pathname: url.pathname, search: url.search, hash: url.hash });
      }),
      replaceState: vi.fn((_state: unknown, _title: string, href: string) => {
        const url = new URL(href, `http://app.test${location.pathname}`);
        Object.assign(location, { pathname: url.pathname, search: url.search, hash: url.hash });
      }),
    };
    class PopStateEvent extends Event {}
    vi.stubGlobal("PopStateEvent", PopStateEvent);
    vi.stubGlobal("window", { location, history, scrollTo: vi.fn(), dispatchEvent: (event: Event) => { events.push(event.type); return true; } });
    return { location, history, events };
  }
  const click = () => ({ defaultPrevented: false, button: 0, metaKey: false, ctrlKey: false, shiftKey: false, altKey: false, preventDefault: vi.fn() });

  it("an Ask HANNAH OS link opens This computer at /system with the request in ?q=, as SystemPage reads it", () => {
    const browser = stubBrowser(ROUTE_PATHS.settings);
    const markup = renderToStaticMarkup(createElement(SettingsIndex, { env: { desktopApp: true, hannahOS: "up", signedIn: true, devBuild: false, notifications: true, companionCharacter: false } }));
    const href = markup.match(/href="([^"]*\?ask=1[^"]*)"/)?.[1]?.replace(/&amp;/g, "&");
    expect(href).toBeTruthy();
    const event = click();
    onTargetClick(event as never, OS_ASKS.network);
    expect(event.preventDefault).toHaveBeenCalled();
    expect(browser.history.pushState).toHaveBeenCalledTimes(1);
    expect(browser.location.pathname).toBe(ROUTE_PATHS.system);
    expect(browser.events).toEqual(["popstate"]);
    // SystemPage's takeAskRequest: has("ask"), then q is the prefill.
    const params = new URLSearchParams(browser.location.search);
    expect(params.has("ask")).toBe(true);
    expect(params.get("q")).toBe(OS_ASKS.network.prompt);
  });

  it("a section link on the Settings page focuses the section without leaving it", () => {
    const browser = stubBrowser(ROUTE_PATHS.settings);
    const element = { scrollIntoView: vi.fn(), hasAttribute: () => false, setAttribute: vi.fn(), focus: vi.fn() };
    vi.stubGlobal("document", { getElementById: (id: string) => (id === SETTINGS_ANCHORS.privacy ? element : null) });
    const event = click();
    onTargetClick(event as never, { kind: "section", anchor: SETTINGS_ANCHORS.privacy, label: "Privacy" });
    expect(event.preventDefault).toHaveBeenCalled();
    expect(element.setAttribute).toHaveBeenCalledWith("tabindex", "-1");
    expect(element.focus).toHaveBeenCalled();
    expect(browser.history.pushState).not.toHaveBeenCalled();
    expect(browser.location.hash).toBe(`#${SETTINGS_ANCHORS.privacy}`);
    expect(focusSection("settings-missing")).toBe(false);
  });

  it("a modified click keeps the browser's own behaviour", () => {
    const browser = stubBrowser(ROUTE_PATHS.settings);
    const event = { ...click(), metaKey: true };
    onTargetClick(event as never, OS_ASKS.network);
    expect(event.preventDefault).not.toHaveBeenCalled();
    expect(browser.history.pushState).not.toHaveBeenCalled();
  });
});
