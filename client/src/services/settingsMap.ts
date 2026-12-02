/**
 * The settings map: the 22 sections of the HANNAH OS desktop specification
 * (Settings, section 14), each pointing at the place in the app that really
 * changes it, or saying why it can't be changed here.
 *
 * Pure: `resolveSettings(env)` decides availability from an environment object
 * alone, so every combination can be tested. `useSettingsEnvironment`
 * (components/settings/) fills the object in at runtime.
 *
 * Three kinds of target:
 *   section  a section of the Settings page (an element id on that page)
 *   screen   another screen of the app (routes.ts)
 *   ask      HANNAH OS only: the "This computer" screen's Ask box, filled in
 *            with a request. The Intelligence Service plans it, the plan shows
 *            each step's risk, and nothing changes until it's approved (with the
 *            administrator password when polkit asks). `actions` lists the
 *            broker action ids (hannah-os/platform/hannah_os/catalog) the
 *            request is about; the tests check each id exists in the catalog.
 */
import type { AppScreen } from "../routes";

export type SettingsSectionId =
  | "appearance" | "personalization" | "accounts" | "privacy" | "security" | "network" | "bluetooth" | "audio" | "display" | "power"
  | "storage" | "applications" | "ai-models" | "ai-agents" | "memory" | "voice" | "companion-character" | "device-management"
  | "notifications" | "updates" | "developer-options" | "recovery-diagnostics";

export type SettingsTarget =
  | { kind: "section"; anchor: string; label: string }
  | { kind: "screen"; screen: AppScreen; label: string }
  | { kind: "ask"; prompt: string; actions: readonly string[]; label: string };

/** What the page knows about where it runs. Every field is something the app can check. */
export type SettingsEnvironment = {
  /** The HANNAH desktop app (Electron), on any operating system. */
  desktopApp: boolean;
  /**
   * HANNAH OS's Intelligence Service: "absent" without the bridge (not HANNAH OS),
   * "checking" while asking, "service-down" when the bridge is there but the service didn't answer.
   */
  hannahOS: "absent" | "checking" | "service-down" | "up";
  /** Signed in to an account on this server. */
  signedIn: boolean;
  /** A development or test build (ChaosEngine.available()). */
  devBuild: boolean;
  /** This app can show notifications here (the Notification API exists). */
  notifications: boolean;
  /** The companion character's settings component is part of this build. */
  companionCharacter: boolean;
};

export type SettingsEntry = { id: SettingsSectionId; title: string; description: string; keywords: readonly string[] };

export type ResolvedSettingsEntry = SettingsEntry & (
  | { available: true; target: SettingsTarget; also: SettingsTarget[] }
  | { available: false; unavailable: string }
);

/** Element ids of the Settings page's own sections. */
export const SETTINGS_ANCHORS = {
  connection: "settings-connection",
  account: "settings-account",
  voice: "settings-voice",
  privacy: "settings-privacy",
  notifications: "settings-notifications",
  desktopAccess: "settings-desktop-access",
  desktopApp: "settings-desktop-app",
  appearance: "settings-appearance",
  data: "settings-data",
  backup: "settings-backup",
  setup: "settings-setup",
  setupCheck: "settings-setup-check",
  diagnostics: "settings-diagnostics",
  developer: "settings-developer",
  companion: "settings-companion",
} as const;

/**
 * The companion character's settings (CompanionSettings) come from another
 * change. Until it is merged this stays false and the entry says "Not in this
 * build"; the lead flips it when CompanionSettings is mounted at
 * SETTINGS_ANCHORS.companion.
 */
export const COMPANION_SETTINGS_IN_BUILD = false;

export const UNAVAILABLE = {
  notDesktop: "Only in the HANNAH desktop app on HANNAH OS. Here your operating system's own settings manage this.",
  notHannahOS: "Only on HANNAH OS. On this computer, your operating system's own settings manage this.",
  checking: "Checking for HANNAH OS on this computer…",
  serviceDown: "HANNAH OS's Intelligence Service isn't running for you yet. It starts with your desktop session.",
  notSignedIn: "Sign in to an account (Settings → Account) first: devices belong to an account.",
  notInBuild: "Not in this build.",
  developer: "Developer options are in development and test builds; developer keys need you to sign in.",
  noNotifications: "This app can't show notifications on this device.",
  updatesWeb: "The website is always the current version. Update settings are in the desktop app and on HANNAH OS.",
} as const;

const section = (anchor: string, label: string): SettingsTarget => ({ kind: "section", anchor, label });
const screen = (name: AppScreen, label: string): SettingsTarget => ({ kind: "screen", screen: name, label });
const ask = (prompt: string, actions: readonly string[], label = "Ask HANNAH OS"): SettingsTarget => ({ kind: "ask", prompt, actions, label });

/** Requests for HANNAH OS, each with the broker actions it concerns. */
export const OS_ASKS = {
  network: ask("Show the network status and the Wi-Fi networks in range", ["network.status", "wifi.scan", "wifi.connect", "network.connections"]),
  bluetooth: ask("List my Bluetooth devices", ["bluetooth.devices", "bluetooth.power", "bluetooth.pair", "bluetooth.remove"]),
  audio: ask("Show my sound devices and volume", ["audio.status", "audio.set_volume"]),
  display: ask("List my displays and their brightness", ["display.list", "display.brightness"]),
  power: ask("Show the battery and power status", ["power.status", "power.suspend"]),
  users: ask("List the user accounts on this computer", ["users.list", "users.create"], "Computer accounts"),
  updates: ask("Check for updates", ["updates.check", "updates.status", "updates.apply"]),
  recovery: ask("Show the recovery status and any failed services", ["recovery.status", "service.failed"]),
  storage: ask("Show disk usage", ["disk.usage"], "Disk usage"),
  security: ask("Summarize security events", ["security.events"], "Security events"),
  apps: ask("List installed applications", ["apps.list", "apps.search", "apps.install", "apps.remove"]),
  devices: ask("List connected hardware", ["devices.list"], "Connected hardware"),
} as const;

type Definition = SettingsEntry & { resolve: (env: SettingsEnvironment) => { target: SettingsTarget; also?: SettingsTarget[] } | string };

/** Why HANNAH OS can't be asked here, or null when it can. */
export function hannahOSUnavailable(env: SettingsEnvironment): string | null {
  if (env.hannahOS === "up") return null;
  if (env.hannahOS === "checking") return UNAVAILABLE.checking;
  if (env.hannahOS === "service-down") return UNAVAILABLE.serviceDown;
  return env.desktopApp ? UNAVAILABLE.notHannahOS : UNAVAILABLE.notDesktop;
}

/** Only HANNAH OS can change this. */
const osOnly = (target: SettingsTarget) => (env: SettingsEnvironment) => hannahOSUnavailable(env) ?? { target };
/** An in-app place everywhere, plus a HANNAH OS request when it's there. */
const withOS = (target: SettingsTarget, os: SettingsTarget) => (env: SettingsEnvironment) => ({ target, also: hannahOSUnavailable(env) ? [] : [os] });

const DEFINITIONS: Definition[] = [
  { id: "appearance", title: "Appearance", description: "Text size; motion follows your system's reduced-motion setting.", keywords: ["text size", "font", "theme", "motion"],
    resolve: () => ({ target: section(SETTINGS_ANCHORS.appearance, "Appearance") }) },
  { id: "personalization", title: "Personalization", description: "HANNAH's persona and the style she learns from your feedback.", keywords: ["persona", "style", "personality"],
    resolve: () => ({ target: screen("accountability", "Memory & style") }) },
  { id: "accounts", title: "Accounts", description: "Your HANNAH account, provider keys and sync; on HANNAH OS, this computer's user accounts.", keywords: ["sign in", "users", "provider keys", "sync", "login"],
    resolve: withOS(section(SETTINGS_ANCHORS.account, "Account"), OS_ASKS.users) },
  { id: "privacy", title: "Privacy", description: "Where AI requests may go (local, private, cloud or hybrid) and how Auto chooses a model.", keywords: ["routing", "local", "private", "cloud", "hybrid", "data"],
    resolve: () => ({ target: section(SETTINGS_ANCHORS.privacy, "Privacy") }) },
  { id: "security", title: "Security", description: "Credentials kept in the Secure Vault; on HANNAH OS, the system's security events.", keywords: ["vault", "passwords", "secrets", "credentials"],
    resolve: withOS(screen("vault", "Secure Vault"), OS_ASKS.security) },
  { id: "network", title: "Network", description: "Wi-Fi, wired connections, DNS and hotspot, through HANNAH OS's NetworkManager actions.", keywords: ["wifi", "wi-fi", "internet", "dns", "ip", "hotspot"],
    resolve: osOnly(OS_ASKS.network) },
  { id: "bluetooth", title: "Bluetooth", description: "Turn Bluetooth on or off, pair and forget devices.", keywords: ["pair", "headphones", "wireless"],
    resolve: osOnly(OS_ASKS.bluetooth) },
  { id: "audio", title: "Audio", description: "Sound devices and volume.", keywords: ["sound", "volume", "speaker", "microphone"],
    resolve: osOnly(OS_ASKS.audio) },
  { id: "display", title: "Display", description: "Displays and screen brightness.", keywords: ["screen", "monitor", "brightness"],
    resolve: osOnly(OS_ASKS.display) },
  { id: "power", title: "Power", description: "Battery, power status and suspend.", keywords: ["battery", "suspend", "sleep", "shutdown"],
    resolve: osOnly(OS_ASKS.power) },
  { id: "storage", title: "Storage", description: "What HANNAH keeps on this device; on HANNAH OS, disk usage.", keywords: ["disk", "space", "data", "clear"],
    resolve: withOS(section(SETTINGS_ANCHORS.data, "Your data"), OS_ASKS.storage) },
  { id: "applications", title: "Applications", description: "Installed apps; install, remove and update them with your approval.", keywords: ["apps", "install", "flatpak", "packages", "uninstall"],
    resolve: osOnly(OS_ASKS.apps) },
  { id: "ai-models", title: "AI Models", description: "Which models fit your hardware and budget, local or hosted.", keywords: ["model", "llm", "local model", "provider"],
    resolve: () => ({ target: screen("models", "Models") }) },
  { id: "ai-agents", title: "AI Agents", description: "The agents HANNAH can hand work to, and their settings.", keywords: ["agents", "workforce", "bots"],
    resolve: () => ({ target: screen("agents", "Agents") }) },
  { id: "memory", title: "Memory", description: "What HANNAH remembers: view, correct and delete.", keywords: ["remember", "forget", "knowledge"],
    resolve: () => ({ target: screen("accountability", "Memory & style") }) },
  { id: "voice", title: "Voice", description: "How HANNAH speaks and listens, and the \"Hey HANNAH\" wake word.", keywords: ["speech", "tts", "stt", "wake word", "microphone"],
    resolve: () => ({ target: section(SETTINGS_ANCHORS.voice, "Voice") }) },
  { id: "companion-character", title: "Companion Character", description: "The 3D companion: shown or hidden, motion and appearance.", keywords: ["avatar", "3d", "character", "companion"],
    resolve: (env) => (env.companionCharacter ? { target: section(SETTINGS_ANCHORS.companion, "Companion") } : UNAVAILABLE.notInBuild) },
  { id: "device-management", title: "Device Management", description: "Hubs, robots and devices on your account; on HANNAH OS, the hardware connected to this computer.", keywords: ["devices", "hardware", "usb", "robots", "iot", "hub"],
    resolve: (env) => {
      const os = hannahOSUnavailable(env) ? null : OS_ASKS.devices;
      if (env.signedIn) return { target: screen("devices", "Devices"), also: os ? [os] : [] };
      return os ? { target: os } : UNAVAILABLE.notSignedIn;
    } },
  { id: "notifications", title: "Notifications", description: "Whether reminders and automation results may notify you.", keywords: ["alerts", "reminders", "permission"],
    resolve: (env) => (env.notifications ? { target: section(SETTINGS_ANCHORS.notifications, "Notifications") } : UNAVAILABLE.noNotifications) },
  { id: "updates", title: "Updates", description: "Updates for HANNAH OS and the desktop app.", keywords: ["update", "upgrade", "version", "channel"],
    resolve: (env) => {
      if (!hannahOSUnavailable(env)) return { target: OS_ASKS.updates, also: [section(SETTINGS_ANCHORS.desktopApp, "Desktop app updates")] };
      if (env.desktopApp) return { target: section(SETTINGS_ANCHORS.desktopApp, "Desktop app") };
      return UNAVAILABLE.updatesWeb;
    } },
  { id: "developer-options", title: "Developer Options", description: "Chaos mode in development builds; developer API keys for signed-in accounts.", keywords: ["developer", "api keys", "debug", "chaos"],
    resolve: (env) => {
      if (env.devBuild) return { target: section(SETTINGS_ANCHORS.developer, "Developer"), also: env.signedIn ? [section(SETTINGS_ANCHORS.account, "Developer keys")] : [] };
      if (env.signedIn) return { target: section(SETTINGS_ANCHORS.account, "Developer keys") };
      return UNAVAILABLE.developer;
    } },
  { id: "recovery-diagnostics", title: "Recovery and Diagnostics", description: "Setup check, error log, backup and restore; on HANNAH OS, recovery status and failed services.", keywords: ["diagnostics", "errors", "backup", "restore", "recovery", "logs"],
    resolve: withOS(section(SETTINGS_ANCHORS.diagnostics, "Diagnostics"), OS_ASKS.recovery) },
];

/** The 22 sections, in the specification's order, without their availability. */
export const SETTINGS_SECTIONS: readonly SettingsEntry[] = DEFINITIONS.map(({ resolve: _resolve, ...entry }) => entry);

/** Every section with where it goes in this environment, or why it can't. */
export function resolveSettings(env: SettingsEnvironment): ResolvedSettingsEntry[] {
  return DEFINITIONS.map(({ resolve, ...entry }) => {
    const result = resolve(env);
    return typeof result === "string"
      ? { ...entry, available: false as const, unavailable: result }
      : { ...entry, available: true as const, target: result.target, also: result.also ?? [] };
  });
}

/** Entries whose title, description or keywords contain every word of the query. */
export function filterSettings<T extends SettingsEntry>(entries: readonly T[], query: string): T[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (!words.length) return [...entries];
  return entries.filter((entry) => {
    const text = [entry.title, entry.description, ...entry.keywords].join(" ").toLowerCase();
    return words.every((word) => text.includes(word));
  });
}

/** The address a target opens, under the app's base path. */
export function targetHref(target: SettingsTarget, paths: { screen: (name: AppScreen) => string }): string {
  if (target.kind === "section") return `${paths.screen("settings")}#${target.anchor}`;
  if (target.kind === "screen") return paths.screen(target.screen);
  return `${paths.screen("system")}?ask=1&q=${encodeURIComponent(target.prompt)}`;
}
