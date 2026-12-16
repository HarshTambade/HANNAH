import { app, BrowserWindow, dialog, globalShortcut, ipcMain, Menu, nativeImage, screen, shell, Tray, type MenuItemConstructorOptions } from "electron";
// A named import: electron-updater is compiled with __esModule and has no
// default export, so a default import is undefined at runtime and crashed the
// app on launch in 1.3.0.
import { autoUpdater } from "electron-updater";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { createCapacitorElectronApp } from "@capawesome/capacitor-electron";
import config from "./capacitor.electron.config";
import { installHannahOS } from "./electron-hannah-os";
// Older and low-end PCs: GPU fallback and deferred startup work (electron-performance.ts).
import { rmSync } from "node:fs";
import { decideHardwareAcceleration, deferUntilLoaded, GPU_FALLBACK_FILE, gpuFallbackRecord, isGpuCrash } from "./electron-performance";
const REPOSITORY = "https://github.com/HarshTambade/HANNAH";
const isMac = process.platform === "darwin";
/** The one global shortcut: bring HANNAH to the front on the chat screen. */
const TALK_SHORTCUT = "CommandOrControl+Shift+H";
/** `hannah://<screen>` links open one of these screens; anything else is ignored. */
const DEEP_LINK_SCREENS: Record<string, string> = {
  chat: "/chat", dashboard: "/dashboard", agents: "/agents", models: "/models", memory: "/memory",
  automations: "/automations", settings: "/settings", marketplace: "/marketplace", integrations: "/integrations",
  system: "/system",
  // HANNAH OS: Super+Space runs `xdg-open hannah://ask`; the System screen opens with its ask box focused.
  ask: "/system?ask=1",
};
type UpdateChannel = "stable" | "beta";
type UpdateSettings = { channel: UpdateChannel };
type UpdateHistoryEntry = { version: string; at: number };

// Links and sign-in pages (Google and Microsoft refuse sign-in inside an app's
// web view) open in the system browser; the app never opens new windows itself.
app.on("web-contents-created", (_event, contents) => {
  contents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
});

// Windows shows notifications (reminders) only for an app whose identity
// matches its installer; electron-builder uses the appId for it.
if (process.platform === "win32") app.setAppUserModelId("com.hannah.companion");

// ---------- settings kept in the app's data folder (never in the web page) ----------

function dataFile(name: string) {
  const folder = app.getPath("userData");
  mkdirSync(folder, { recursive: true });
  return path.join(folder, name);
}

function readJson<T>(name: string, fallback: T): T {
  try {
    return existsSync(dataFile(name)) ? (JSON.parse(readFileSync(dataFile(name), "utf8")) as T) : fallback;
  } catch {
    return fallback;
  }
}

function writeJson(name: string, value: unknown) {
  try {
    writeFileSync(dataFile(name), JSON.stringify(value, null, 2));
  } catch {
    // The setting still applies for this run.
  }
}

function readUpdateSettings(): UpdateSettings {
  const saved = readJson<Partial<UpdateSettings>>("update-settings.json", {});
  return { channel: saved.channel === "beta" ? "beta" : "stable" };
}

/** Versions this installation has run, newest first (the update history). */
function recordVersion(): UpdateHistoryEntry[] {
  const history = readJson<UpdateHistoryEntry[]>("update-history.json", []).filter((entry) => entry && typeof entry.version === "string");
  if (history[0]?.version !== app.getVersion()) {
    history.unshift({ version: app.getVersion(), at: Date.now() });
    writeJson("update-history.json", history.slice(0, 50));
  }
  return history;
}

// ---------- updates ----------

autoUpdater.autoDownload = true;
autoUpdater.autoInstallOnAppQuit = true;
autoUpdater.allowDowngrade = false;
const UPDATE_CHECK_EVERY_MS = 4 * 60 * 60 * 1000;
let updateSettings = readUpdateSettings();
// Beta: releases marked as pre-releases on GitHub (tags such as v1.5.0-beta.1).
autoUpdater.allowPrerelease = updateSettings.channel === "beta";
let lastUpdateCheck: { at: number; outcome: string; version?: string } | null = null;

function applyUpdateChannel(channel: UpdateChannel) {
  updateSettings = { channel };
  autoUpdater.allowPrerelease = channel === "beta";
  writeJson("update-settings.json", updateSettings);
}

/** Tell the page (as a window event, the way its toast listens). */
function tellPage(event: string, detail: unknown) {
  for (const window of BrowserWindow.getAllWindows()) {
    if (!window.webContents.getURL().startsWith("capacitor-electron://")) continue;
    void window.webContents.executeJavaScript(`window.dispatchEvent(new CustomEvent(${JSON.stringify(event)}, { detail: ${JSON.stringify(detail)} }))`).catch(() => undefined);
  }
}

/** Is version a newer than b? Numeric parts (1.10.0 > 1.9.3); a pre-release sorts before its release. */
function isNewerVersion(a: string, b: string): boolean {
  const parse = (value: string) => {
    const [core, pre = ""] = String(value).trim().replace(/^v/i, "").split("-", 2);
    return { parts: core.split(".").map((part) => Number.parseInt(part, 10) || 0), pre };
  };
  const left = parse(a);
  const right = parse(b);
  for (let index = 0; index < Math.max(left.parts.length, right.parts.length); index += 1) {
    const diff = (left.parts[index] ?? 0) - (right.parts[index] ?? 0);
    if (diff) return diff > 0;
  }
  if (left.pre === right.pre) return false;
  if (!left.pre) return true;
  if (!right.pre) return false;
  return left.pre > right.pre;
}

/** Where the updater is, for the page's forced-update screen (window event "hannah:update-state"). */
type UpdateState = { state: "idle" | "checking" | "up-to-date" | "available" | "downloading" | "downloaded" | "error"; version?: string; percent?: number; error?: string };
let updateState: UpdateState = { state: "idle" };
function setUpdateState(next: UpdateState) {
  updateState = next;
  tellPage("hannah:update-state", updateState);
}

autoUpdater.on("checking-for-update", () => {
  if (updateState.state !== "downloading" && updateState.state !== "downloaded") setUpdateState({ state: "checking" });
});
autoUpdater.on("update-available", (info) => {
  lastUpdateCheck = { at: Date.now(), outcome: "available", version: info.version };
  // autoDownload: the download starts right away.
  setUpdateState({ state: "downloading", version: info.version, percent: 0 });
});
autoUpdater.on("update-not-available", () => {
  lastUpdateCheck = { at: Date.now(), outcome: "up-to-date" };
  setUpdateState({ state: "up-to-date" });
});
autoUpdater.on("download-progress", (progress) => {
  const percent = Math.max(0, Math.min(100, Math.round(Number(progress?.percent) || 0)));
  setUpdateState({ state: "downloading", version: updateState.version, percent });
});
let downloadedVersion: string | null = null;
autoUpdater.on("update-downloaded", (info) => {
  downloadedVersion = info.version;
  lastUpdateCheck = { at: Date.now(), outcome: "downloaded", version: info.version };
  setUpdateState({ state: "downloaded", version: info.version, percent: 100 });
  tellPage("hannah:update-available", { version: info.version, channel: updateSettings.channel, releaseNotesUrl: `${REPOSITORY}/releases/tag/v${info.version}` });
});
autoUpdater.on("error", (error) => {
  lastUpdateCheck = { at: Date.now(), outcome: `failed: ${error?.message ?? "unknown error"}` };
  // A downloaded update still installs; otherwise the page offers the installer instead.
  if (!downloadedVersion) setUpdateState({ state: "error", version: updateState.version, error: error?.message ?? "unknown error" });
});

async function checkForUpdates(): Promise<{ available: boolean; version?: string; outcome: string }> {
  if (!app.isPackaged) return { available: false, outcome: "development build: updates are checked in the installed app" };
  try {
    const result = await autoUpdater.checkForUpdates();
    const latest = result?.updateInfo?.version;
    const available = Boolean(latest && isNewerVersion(latest, app.getVersion()));
    lastUpdateCheck = { at: Date.now(), outcome: available ? "available" : "up-to-date", ...(latest ? { version: latest } : {}) };
    return { available, outcome: lastUpdateCheck.outcome, ...(latest ? { version: latest } : {}) };
  } catch (error) {
    lastUpdateCheck = { at: Date.now(), outcome: `failed: ${error instanceof Error ? error.message : String(error)}` };
    return { available: false, outcome: lastUpdateCheck.outcome };
  }
}

/** "Update now" on the forced-update screen: find the update and download it (progress arrives as "hannah:update-state"). */
async function downloadUpdate(): Promise<UpdateState> {
  if (!app.isPackaged) return { state: "error", error: "This is a development build; updates work in the installed app." };
  if (downloadedVersion || updateState.state === "downloading") return updateState;
  const result = await checkForUpdates();
  if (result.outcome.startsWith("failed")) setUpdateState({ state: "error", error: result.outcome.replace(/^failed: /, "") });
  else if (!result.available) setUpdateState({ state: "up-to-date" });
  else {
    // The updater's events may have moved on during the check (TypeScript can't see that).
    const now = updateState.state as UpdateState["state"];
    if (now !== "downloading" && now !== "downloaded") setUpdateState({ state: "downloading", version: result.version, percent: 0 });
  }
  return updateState;
}

/** Restart into the downloaded update now instead of at the next quit. */
function installUpdate(): { installing: boolean; outcome: string } {
  if (!downloadedVersion) return { installing: false, outcome: "No update has been downloaded yet." };
  // Let the page get its answer before the app quits.
  setTimeout(() => autoUpdater.quitAndInstall(false, true), 250);
  return { installing: true, outcome: `Restarting into HANNAH ${downloadedVersion}.` };
}

async function checkForUpdatesInteractively() {
  if (!app.isPackaged) {
    await dialog.showMessageBox({ type: "info", message: "Updates are checked in the installed app.", detail: "This is a development build." });
    return;
  }
  const result = await checkForUpdates();
  if (result.outcome.startsWith("failed")) {
    await dialog.showMessageBox({ type: "warning", message: "HANNAH couldn't check for updates.", detail: "Check your connection, or download the latest release from GitHub." });
    return;
  }
  await dialog.showMessageBox({
    type: "info",
    message: result.available ? `HANNAH ${result.version} is available.` : "HANNAH is up to date.",
    detail: result.available ? "It's downloading now and installs when you quit HANNAH." : `You have version ${app.getVersion()}${updateSettings.channel === "beta" ? " (beta channel)" : ""}.`,
  });
}

// ---------- windows, screens and deep links ----------

function mainWindow() {
  // The companion window shows the same app, but it is never "the" HANNAH window.
  const windows = BrowserWindow.getAllWindows().filter((window) => window !== companionWindow);
  const focused = BrowserWindow.getFocusedWindow();
  return windows.find((window) => window.webContents.getURL().startsWith("capacitor-electron://")) ?? (focused !== companionWindow ? focused : null) ?? windows[0];
}

function showWindow() {
  const window = mainWindow();
  if (!window) return null;
  if (window.isMinimized()) window.restore();
  window.show();
  window.focus();
  return window;
}

/** Move the app to one of its screens without reloading it. */
function openScreen(path: string) {
  const window = showWindow();
  if (!window) return;
  // `path` is a fixed screen from the menu or DEEP_LINK_SCREENS, with at most an encoded ?q= for the ask box; JSON.stringify keeps it a string.
  void window.webContents.executeJavaScript(
    `window.history.pushState(null, "", ${JSON.stringify(path)}); window.dispatchEvent(new PopStateEvent("popstate"));`,
  );
}

/** A `hannah://` link: only a known screen name is acted on. Returns the screen path, or null. */
function openDeepLink(url: string): string | null {
  let parsed: URL;
  try {
    parsed = new URL(url);
  } catch {
    return null;
  }
  if (parsed.protocol !== "hannah:") return null;
  const screen = (parsed.hostname || parsed.pathname.replace(/^\/+/, "")).replace(/\/+$/, "").toLowerCase();
  const path = DEEP_LINK_SCREENS[screen];
  if (!path) return null;
  // hannah://ask?q=… (the file manager's "Ask HANNAH about these files") fills the ask box; it never sends.
  const question = screen === "ask" ? (parsed.searchParams.get("q") ?? "").slice(0, 2000) : "";
  const target = question ? `${path}&q=${encodeURIComponent(question)}` : path;
  openScreen(target);
  return target;
}

// HANNAH OS starts the app at login with --hidden: it waits in the tray instead of opening its window.
// Only the first window, and only when the tray exists, so the app can never end up unreachable.
const startHidden = process.argv.includes("--hidden");
let startHiddenHandled = false;
app.on("browser-window-created", (_event, window) => {
  if (!startHidden || startHiddenHandled) return;
  startHiddenHandled = true;
  window.once("show", () => { if (tray && !deepLinkFromArgs(process.argv)) window.hide(); });
});

/** A `hannah://` link among the arguments, or `--ask` (the same as hannah://ask). */
const deepLinkFromArgs = (argv: string[]) => argv.find((arg) => arg.startsWith("hannah://")) ?? (argv.includes("--ask") ? "hannah://ask" : undefined);

// One running copy: a second launch (a double-clicked link on Windows or Linux) hands its link to the first.
const primary = app.requestSingleInstanceLock();
if (!primary) {
  app.quit();
} else {
  app.on("second-instance", (_event, argv) => {
    const link = deepLinkFromArgs(argv);
    if (!link || !openDeepLink(link)) showWindow();
  });
}
app.on("open-url", (event, url) => {
  event.preventDefault();
  if (app.isReady()) openDeepLink(url);
  else app.whenReady().then(() => openDeepLink(url));
});

// ---------- companion window (tray → Companion Window; off by default) ----------

type CompanionBounds = { x: number; y: number; width: number; height: number };
type CompanionWindowSettings = { enabled?: boolean; bounds?: CompanionBounds };
let companionWindow: BrowserWindow | null = null;
let quitting = false;
/** Set while the companion closes because the main window did; its setting stays on. */
let closingWithMainWindow = false;
app.on("before-quit", () => { quitting = true; });
let companionSettings: CompanionWindowSettings = readJson<CompanionWindowSettings>("companion-window.json", {});

// BEGIN clampCompanionBounds (a copy of src/services/companionWindow.ts; the Electron build copies this file alone, and a test keeps the two identical)
function clampCompanionBounds(bounds: { x: number; y: number; width: number; height: number }, area: { x: number; y: number; width: number; height: number }) {
  const finite = (value: number, fallback: number) => (Number.isFinite(value) ? value : fallback);
  const width = Math.round(Math.min(Math.max(finite(bounds.width, 280), 160), 720, Math.max(area.width, 160)));
  const height = Math.round(Math.min(Math.max(finite(bounds.height, 360), 200), 900, Math.max(area.height, 200)));
  const x = Math.round(Math.min(Math.max(finite(bounds.x, area.x + area.width - width - 24), area.x), area.x + Math.max(0, area.width - width)));
  const y = Math.round(Math.min(Math.max(finite(bounds.y, area.y + area.height - height - 24), area.y), area.y + Math.max(0, area.height - height)));
  return { x, y, width, height };
}
// END clampCompanionBounds

/** The companion page on the same origin as the main window, or null before the app page has loaded. */
function companionUrl(): string | null {
  const page = mainWindow()?.webContents.getURL();
  if (!page || !page.startsWith("capacitor-electron://")) return null;
  const target = new URL("/companion", page);
  target.search = "?desktop=1";
  return target.toString();
}

function saveCompanionSettings(change: CompanionWindowSettings) {
  companionSettings = { ...companionSettings, ...change };
  writeJson("companion-window.json", companionSettings);
}

/** A small frameless window, always on top, that can be moved, resized, minimized and hidden. */
function openCompanionWindow() {
  if (companionWindow && !companionWindow.isDestroyed()) {
    if (companionWindow.isMinimized()) companionWindow.restore();
    companionWindow.showInactive();
    return;
  }
  const url = companionUrl();
  if (!url) return;
  const saved = companionSettings.bounds;
  const area = (saved ? screen.getDisplayMatching(saved) : screen.getPrimaryDisplay()).workArea;
  const bounds = clampCompanionBounds(saved ?? { x: Number.NaN, y: Number.NaN, width: 280, height: 360 }, area);
  const window = new BrowserWindow({
    ...bounds,
    minWidth: 160, minHeight: 200, maxWidth: 720, maxHeight: 900,
    // Not OS-minimizable: with no taskbar entry a minimized window can't be brought back on Windows or Linux.
    // The page's own minimize shrinks her to a bubble inside this window instead.
    frame: false, resizable: true, movable: true, minimizable: false, maximizable: false, fullscreenable: false,
    alwaysOnTop: true, skipTaskbar: true, show: false, title: "HANNAH companion", backgroundColor: "#0d1b3d",
    // The page only shows the character; it needs no Node, no preload and no native plugins.
    // backgroundThrottling (the default, kept explicit): hidden or occluded, the 3D character stops drawing.
    webPreferences: { contextIsolation: true, nodeIntegration: false, sandbox: true, backgroundThrottling: true },
  });
  companionWindow = window;
  window.setAlwaysOnTop(true, "floating");
  let saveTimer: NodeJS.Timeout | null = null;
  const rememberBounds = () => {
    if (saveTimer) clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { if (!window.isDestroyed()) saveCompanionSettings({ bounds: window.getBounds() }); }, 400);
  };
  window.on("moved", rememberBounds);
  window.on("resized", rememberBounds);
  // The page's hide button sets this one hash, with a counter after it so a repeat click still navigates
  // (src/services/companionWindow.ts, desktopHideHash); nothing else is acted on.
  window.webContents.on("did-navigate-in-page", (_event, address) => {
    let hash = "";
    try { hash = new URL(address).hash; } catch { return; }
    if (/^#companion-hide(-\d{1,12})?$/.test(hash)) setCompanionWindowEnabled(false);
  });
  // Minimized some other way (a window manager shortcut): the tray menu offers Show Companion.
  window.on("minimize", refreshIndicator);
  window.on("restore", refreshIndicator);
  // It stays on its one page.
  window.webContents.on("will-navigate", (event) => event.preventDefault());
  window.once("ready-to-show", () => window.showInactive());
  window.on("closed", () => {
    if (companionWindow === window) companionWindow = null;
    // Closed some other way (Alt+F4): it stays off. Quitting the app, or closing the main window
    // (which closes this one too), keeps the setting so it comes back with the main window.
    if (!quitting && !closingWithMainWindow && companionSettings.enabled) saveCompanionSettings({ enabled: false });
    closingWithMainWindow = false;
    refreshIndicator();
  });
  void window.loadURL(url);
}

/** Whether the companion window exists but can't be seen (minimized by the window manager, or hidden). */
function companionWindowOutOfSight() {
  return Boolean(companionWindow && !companionWindow.isDestroyed() && (companionWindow.isMinimized() || !companionWindow.isVisible()));
}

/** Tray → Companion Window: brings back a window that is on but out of sight; otherwise turns it on or off. */
function toggleCompanionFromTray() {
  if (companionSettings.enabled === true && companionWindowOutOfSight()) {
    openCompanionWindow();
    refreshIndicator();
    return;
  }
  setCompanionWindowEnabled(companionSettings.enabled !== true);
}

function setCompanionWindowEnabled(enabled: boolean) {
  saveCompanionSettings({ enabled });
  if (enabled) openCompanionWindow();
  else if (companionWindow && !companionWindow.isDestroyed()) companionWindow.close();
  refreshIndicator();
}

// Turned on in an earlier run: open it again once the main page has loaded (never during the CI launch check).
// The companion never outlives the main window: it would be left floating with nothing to tell it what
// HANNAH is doing, and on Windows and Linux it would keep the app running with no way back to HANNAH.
app.on("browser-window-created", (_event, window) => {
  window.webContents.once("did-finish-load", () => {
    if (window === companionWindow || !window.webContents.getURL().startsWith("capacitor-electron://")) return;
    window.once("closed", () => {
      if (quitting || !companionWindow || companionWindow.isDestroyed()) return;
      if (BrowserWindow.getAllWindows().some((other) => other !== companionWindow && !other.isDestroyed() && other.webContents.getURL().startsWith("capacitor-electron://"))) return;
      closingWithMainWindow = true;
      companionWindow.close();
    });
    if (process.env.HANNAH_SMOKE_TEST === "1" || companionSettings.enabled !== true || companionWindow) return;
    openCompanionWindow();
  });
});

// ---------- tray and shortcut ----------

let tray: Tray | null = null;

function trayIcon() {
  const assets = path.join(app.getAppPath(), "assets");
  const file = isMac ? "trayTemplate.png" : process.platform === "win32" ? "tray-16.png" : "tray-32.png";
  const image = nativeImage.createFromPath(path.join(assets, file));
  if (isMac) image.setTemplateImage(true);
  return image;
}

/** HANNAH's app icon (assets/icon.png, generated from public/icon.svg). */
function appIcon() {
  return nativeImage.createFromPath(path.join(app.getAppPath(), "assets", "icon.png"));
}

/**
 * Windows and Linux take the window and taskbar icon from the window itself
 * (the packaged .exe and .desktop icons come from electron-builder); a
 * development run on macOS would otherwise show Electron's icon in the Dock.
 */
function brandWindows() {
  const icon = appIcon();
  if (icon.isEmpty()) return;
  if (isMac) {
    if (!app.isPackaged) app.dock?.setIcon(icon);
    return;
  }
  for (const window of BrowserWindow.getAllWindows()) window.setIcon(icon);
  app.on("browser-window-created", (_event, window) => window.setIcon(icon));
}

type ScreenState = { state: "inactive" | "observing" | "paused"; expiresAt: number | null };
type ScreenControls = {
  stopScreenSession: () => Promise<unknown>;
  pauseScreenSession: (options: { paused: boolean }) => Promise<unknown>;
  stopControl: (options: { emergency?: boolean }) => Promise<unknown>;
  pauseControl: (options: { paused: boolean }) => Promise<unknown>;
  stopAutopilot: (options: { reason?: string }) => Promise<unknown>;
};
type ControlState = { state: "inactive" | "controlling" | "paused"; expiresAt: number | null };
type AutopilotState = { state: "inactive" | "active"; task?: string; expiresAt?: number | null; actions?: number };
let screenIndicator: ScreenState = { state: "inactive", expiresAt: null };
let controlIndicator: ControlState = { state: "inactive", expiresAt: null };
// Autopilot (plugins/desktop-tools/electron/dist/policy.mjs): one task, no dialogs inside its scope, always visible here.
let autopilotIndicator: AutopilotState = { state: "inactive" };
// "Hey HANNAH" listening on this computer (plugins/desktop-tools setWakeListening).
let wakeListening = false;
const screenControls = () => (globalThis as Record<string, unknown>).__hannahDesktopTools as ScreenControls | undefined;
// Stops computer control at once, from anywhere (plugins/desktop-tools/electron/dist/plugin.mjs shows it in the consent dialog).
const STOP_CONTROL_SHORTCUT = isMac ? "Control+Option+Shift+Escape" : "Ctrl+Alt+Shift+Escape";
/**
 * The emergency stop is the one Stop (plugins/desktop-tools/electron/dist/core.mjs): autopilot ends first
 * (so nothing more runs without asking), MCP calls in flight are cancelled, and computer control stops.
 */
function stopEverything() {
  void screenControls()?.stopAutopilot({ reason: "emergency-stop" });
  pilotHost()?.stopAll("emergency-stop");
}

/** While HANNAH may look at the screen or control apps, the tray says so and offers Pause and Stop. */
function refreshIndicator() {
  if (!tray) return;
  const until = (at: number | null) => (at ? new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");
  const controlling = controlIndicator.state === "controlling";
  const autopilot = autopilotIndicator.state === "active";
  tray.setToolTip(autopilot ? `HANNAH is on autopilot until ${until(autopilotIndicator.expiresAt ?? null)}: “${(autopilotIndicator.task ?? "").slice(0, 80)}”. ${STOP_CONTROL_SHORTCUT} stops her.`
    : controlling ? `HANNAH is controlling your computer until ${until(controlIndicator.expiresAt)}. ${STOP_CONTROL_SHORTCUT} stops her.`
    : controlIndicator.state === "paused" ? "HANNAH: computer control paused"
      : screenIndicator.state === "observing" ? `HANNAH can see your screen until ${until(screenIndicator.expiresAt)}` : screenIndicator.state === "paused" ? "HANNAH: screen viewing paused" : wakeListening ? "HANNAH is listening for “Hey HANNAH” (on this computer)" : "HANNAH");
  if (isMac) tray.setTitle(autopilot ? " Autopilot" : controlling ? " Controlling" : controlIndicator.state === "paused" ? " Control paused" : screenIndicator.state === "observing" ? " Seeing screen" : screenIndicator.state === "paused" ? " Paused" : "");
  tray.setContextMenu(trayMenu());
}
function setScreenIndicator(state: ScreenState) {
  screenIndicator = state;
  refreshIndicator();
}
function setWakeIndicator(state: { listening: boolean }) {
  wakeListening = state.listening === true;
  refreshIndicator();
}
function setControlIndicator(state: ControlState) {
  controlIndicator = state;
  refreshIndicator();
}
function setAutopilotIndicator(state: AutopilotState) {
  autopilotIndicator = state?.state === "active" ? state : { state: "inactive" };
  refreshIndicator();
}

function trayMenu() {
  const watching = screenIndicator.state !== "inactive";
  const controlling = controlIndicator.state !== "inactive";
  return Menu.buildFromTemplate([
    ...(autopilotIndicator.state === "active" ? [
      { label: `Autopilot: ${(autopilotIndicator.task ?? "").slice(0, 60)}`, enabled: false },
      { label: "Stop Autopilot Now", accelerator: STOP_CONTROL_SHORTCUT, click: () => stopEverything() },
      { label: "Show What HANNAH Did", click: () => showWindow() },
      { type: "separator" },
    ] as MenuItemConstructorOptions[] : []),
    ...(controlling ? [
      { label: controlIndicator.state === "controlling" ? "HANNAH is controlling your computer" : "Computer control is paused", enabled: false },
      { label: "Stop Controlling Now", ...(autopilotIndicator.state === "active" ? {} : { accelerator: STOP_CONTROL_SHORTCUT }), click: () => stopEverything() },
      { label: controlIndicator.state === "controlling" ? "Pause Control" : "Resume Control", click: () => void screenControls()?.pauseControl({ paused: controlIndicator.state === "controlling" }) },
      { type: "separator" },
    ] as MenuItemConstructorOptions[] : []),
    ...(watching ? [
      { label: screenIndicator.state === "observing" ? "HANNAH can see your screen" : "Screen viewing is paused", enabled: false },
      { label: screenIndicator.state === "observing" ? "Pause Screen Viewing" : "Resume Screen Viewing", click: () => void screenControls()?.pauseScreenSession({ paused: screenIndicator.state === "observing" }) },
      { label: "Stop Screen Viewing", click: () => void screenControls()?.stopScreenSession() },
      { type: "separator" },
    ] as MenuItemConstructorOptions[] : []),
    ...(wakeListening ? [{ label: "Listening for “Hey HANNAH”", enabled: false }, { label: "Turn it off in Settings → Voice", click: () => openScreen("/settings") }, { type: "separator" }] as MenuItemConstructorOptions[] : []),
    { label: "Open HANNAH", click: () => showWindow() },
    { label: "Talk to HANNAH", accelerator: TALK_SHORTCUT, click: () => openScreen("/chat") },
    ...(companionWindowOutOfSight() ? [{ label: "Show Companion", click: () => { openCompanionWindow(); refreshIndicator(); } }] as MenuItemConstructorOptions[] : []),
    { label: "Companion Window", type: "checkbox", checked: companionSettings.enabled === true, click: () => toggleCompanionFromTray() },
    { type: "separator" },
    { label: "Check for Updates…", click: () => void checkForUpdatesInteractively() },
    { type: "separator" },
    { label: isMac ? "Quit HANNAH" : "Exit", click: () => app.quit() },
  ]);
}

function buildTray() {
  try {
    const icon = trayIcon();
    if (icon.isEmpty()) return;
    tray = new Tray(icon);
    tray.setToolTip("HANNAH");
    tray.setContextMenu(trayMenu());
    tray.on("click", () => showWindow());
  } catch (error) {
    console.error("HANNAH couldn't add its tray icon.", error);
    tray = null;
  }
}

function buildMenu() {
  const separator: MenuItemConstructorOptions = { type: "separator" };
  const go: MenuItemConstructorOptions[] = [
    { label: "Chat", accelerator: "CmdOrCtrl+1", click: () => openScreen("/chat") },
    { label: "Dashboard", accelerator: "CmdOrCtrl+2", click: () => openScreen("/dashboard") },
    { label: "Agents", accelerator: "CmdOrCtrl+3", click: () => openScreen("/agents") },
    { label: "Models", accelerator: "CmdOrCtrl+4", click: () => openScreen("/models") },
    { label: "Memory and Style", accelerator: "CmdOrCtrl+5", click: () => openScreen("/memory") },
    { label: "Automations", accelerator: "CmdOrCtrl+6", click: () => openScreen("/automations") },
    separator,
    { label: "Marketplace", click: () => openScreen("/marketplace") },
    { label: "Integrations", click: () => openScreen("/integrations") },
    separator,
    { label: "Back", accelerator: isMac ? "Cmd+[" : "Alt+Left", click: () => BrowserWindow.getFocusedWindow()?.webContents.navigationHistory.goBack() },
    { label: "Forward", accelerator: isMac ? "Cmd+]" : "Alt+Right", click: () => BrowserWindow.getFocusedWindow()?.webContents.navigationHistory.goForward() },
  ];
  const settings: MenuItemConstructorOptions = { label: isMac ? "Settings…" : "Settings", accelerator: "CmdOrCtrl+,", click: () => openScreen("/settings") };
  const updates: MenuItemConstructorOptions = { label: "Check for Updates…", click: () => void checkForUpdatesInteractively() };

  const template: MenuItemConstructorOptions[] = [
    ...(isMac
      ? [{
        label: app.name,
        submenu: [
          { role: "about" },
          updates,
          separator,
          settings,
          separator,
          { role: "services" },
          separator,
          { role: "hide" },
          { role: "hideOthers" },
          { role: "unhide" },
          separator,
          { role: "quit" },
        ],
      } as MenuItemConstructorOptions]
      : []),
    {
      label: isMac ? "File" : "&File",
      submenu: isMac ? [{ role: "close" }] : [settings, separator, { role: "quit", label: "Exit" }],
    },
    // Copy, paste, undo and select-all only work in Electron when an Edit menu provides them.
    { role: "editMenu" },
    {
      label: isMac ? "View" : "&View",
      submenu: [
        { role: "reload" },
        ...(app.isPackaged ? [] : [{ role: "toggleDevTools" } as MenuItemConstructorOptions]),
        separator,
        { role: "resetZoom" },
        { role: "zoomIn" },
        { role: "zoomOut" },
        separator,
        { role: "togglefullscreen" },
      ],
    },
    { label: isMac ? "Go" : "&Go", submenu: [{ label: "Talk to HANNAH", accelerator: TALK_SHORTCUT, click: () => openScreen("/chat") }, separator, ...go] },
    { role: "windowMenu" },
    {
      role: "help",
      submenu: [
        ...(isMac ? [] : [updates, separator]),
        { label: "HANNAH Documentation", click: () => void shell.openExternal(`${REPOSITORY}#readme`) },
        { label: "Release Notes", click: () => void shell.openExternal(`${REPOSITORY}/releases`) },
        { label: "Report a Problem", click: () => void shell.openExternal(`${REPOSITORY}/issues/new`) },
        ...(isMac ? [] : [separator, { role: "about", label: "About HANNAH" } as MenuItemConstructorOptions]),
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

/** What the desktop app offers, for Settings → Desktop app and for checks. */
function desktopInfo() {
  return {
    version: app.getVersion(),
    packaged: app.isPackaged,
    platform: process.platform,
    arch: process.arch,
    channel: updateSettings.channel,
    prerelease: autoUpdater.allowPrerelease,
    lastUpdateCheck,
    updateState,
    updateHistory: readJson<UpdateHistoryEntry[]>("update-history.json", []),
    shortcut: { accelerator: TALK_SHORTCUT, registered: globalShortcut.isRegistered(TALK_SHORTCUT) },
    tray: tray !== null,
    // HANNAH's own icon loaded (assets/icon.png); the CI launch check fails without it.
    appIcon: !appIcon().isEmpty(),
    deepLinks: { scheme: "hannah", screens: Object.keys(DEEP_LINK_SCREENS), registered: app.isPackaged ? app.isDefaultProtocolClient("hannah") : false },
    companionWindow: { enabled: companionSettings.enabled === true, open: Boolean(companionWindow && !companionWindow.isDestroyed()) },
  };
}

// The HannahDesktop plugin (plugins/desktop-tools) reaches these; the web page can't call Electron directly.
(globalThis as Record<string, unknown>).__hannahMain = {
  desktopInfo,
  setUpdateChannel: (channel: unknown) => { applyUpdateChannel(channel === "beta" ? "beta" : "stable"); return desktopInfo(); },
  checkForUpdates,
  downloadUpdate,
  installUpdate,
  openDeepLink,
  setScreenIndicator,
  setControlIndicator,
  setAutopilotIndicator,
  setWakeIndicator,
};

// ---------- HANNAH Pilot (plugins/desktop-tools/electron/dist/pilot-host.mjs) ----------
// The Pilot host lives in the HannahDesktop plugin: overlay, confirmation pill, talk shortcut, Esc twice
// and takeover. It sends its events ("hannah:pilot-stop", "hannah:pilot-user-input",
// "hannah:pilot-push-to-talk") to the page through tellPage, and the emergency stop stops Pilot too.
type PilotHostMain = { stopAll: (reason: string) => unknown };
function pilotHost() {
  return (globalThis as Record<string, unknown>).__hannahPilot as PilotHostMain | undefined;
}
((globalThis as Record<string, unknown>).__hannahMain as Record<string, unknown>).tellPage = tellPage;
// ---------- end HANNAH Pilot ----------

// ---------- older and low-end PCs ----------

// GPU acceleration off for this launch when asked (HANNAH_DISABLE_GPU=1, --disable-gpu) or when the
// GPU process crashed in an earlier run of this version: a bad or old graphics driver otherwise
// brings a blank or flickering window every launch. Must happen before the app is ready.
const gpuDecision = decideHardwareAcceleration({ argv: process.argv, env: process.env, record: readJson<unknown>(GPU_FALLBACK_FILE, null), version: app.getVersion() });
if (gpuDecision.forgetRecord) {
  try { rmSync(dataFile(GPU_FALLBACK_FILE), { force: true }); } catch { /* checked again next launch */ }
}
if (gpuDecision.disable) {
  app.disableHardwareAcceleration();
  console.log(`HANNAH: GPU acceleration is off (${gpuDecision.why === "crash" ? "the GPU process crashed in an earlier run of this version" : gpuDecision.why === "env" ? "HANNAH_DISABLE_GPU" : "--disable-gpu"}).`);
}
let gpuCrashRecorded = false;
app.on("child-process-gone", (_event, details) => {
  if (gpuCrashRecorded || !isGpuCrash(details)) return;
  gpuCrashRecorded = true;
  writeJson(GPU_FALLBACK_FILE, gpuFallbackRecord(details, app.getVersion()));
  console.error(`HANNAH: the GPU process stopped (${details.reason}); the next launch of this version runs without GPU acceleration.`);
});

// Work that can wait (the update check) runs a few seconds after the app page first loads, not
// while it is starting: on a slow disk or CPU that competes with the first paint.
const afterStartup: Array<() => void> = [];
let startupHasSettled = false;
// The fallback (the page never loaded) can come before a very slow start is ready; the work waits for that.
const startupSettled = deferUntilLoaded(() => void app.whenReady().then(() => {
  startupHasSettled = true;
  for (const task of afterStartup.splice(0)) task();
}), { delayMs: 8_000, fallbackMs: 60_000 });
/** Run `task` once startup has settled (see startupSettled), or now if it already has. */
function whenStartupSettled(task: () => void) {
  if (startupHasSettled) task();
  else afterStartup.push(task);
}
app.on("browser-window-created", (_event, window) => {
  // Background windows throttle timers and animations (Electron's default, kept explicit).
  window.webContents.setBackgroundThrottling(true);
  window.webContents.once("did-finish-load", () => {
    if (window.webContents.getURL().startsWith("capacitor-electron://")) startupSettled.loaded();
  });
});

app.whenReady().then(() => {
  app.setAboutPanelOptions({
    applicationName: "HANNAH",
    applicationVersion: app.getVersion(),
    copyright: "© 2026 Harsh Tambade and HANNAH contributors",
    website: REPOSITORY,
    ...(isMac ? {} : { iconPath: path.join(app.getAppPath(), "assets", "icon.png") }),
  });
  brandWindows();
  buildMenu();
  buildTray();
  recordVersion();
  if (!globalShortcut.register(TALK_SHORTCUT, () => openScreen("/chat"))) console.error(`HANNAH couldn't register ${TALK_SHORTCUT}; another app holds it.`);
  // The emergency stop works even when HANNAH's window is hidden or another app is in front.
  if (!globalShortcut.register(STOP_CONTROL_SHORTCUT, stopEverything)) console.error(`HANNAH couldn't register ${STOP_CONTROL_SHORTCUT} (emergency stop); use the HANNAH menu to stop control.`);
  // hannah:// links. Registered for the installed app only, so a development copy doesn't take over the scheme.
  if (app.isPackaged) app.setAsDefaultProtocolClient("hannah");
  const link = deepLinkFromArgs(process.argv);
  if (link) setTimeout(() => openDeepLink(link), 1500);
});

app.on("will-quit", () => globalShortcut.unregisterAll());

whenStartupSettled(() => {
  if (!app.isPackaged) return;
  void autoUpdater.checkForUpdatesAndNotify().catch(() => {
    console.error("HANNAH could not check for desktop updates.");
  });
  // A copy left open for days still finds new releases: check again every few hours.
  setInterval(() => {
    if (downloadedVersion) return;
    void autoUpdater.checkForUpdates().catch(() => console.error("HANNAH could not check for desktop updates."));
  }, UPDATE_CHECK_EVERY_MS).unref?.();
});

ipcMain.handle("hannah:check-for-updates", () => checkForUpdates());

// CI launch check: start, load the app page, print a marker and quit.
// Any crash on the way (like a bad import) fails the build instead of shipping.
if (process.env.HANNAH_SMOKE_TEST === "1") {
  // Also written to a file: Windows GUI apps don't always reach the console.
  const report = (line: string) => {
    console.log(line);
    if (process.env.HANNAH_SMOKE_FILE) {
      try {
        writeFileSync(process.env.HANNAH_SMOKE_FILE, `${line}\n`);
      } catch {
        // The console line is still there.
      }
    }
  };
  // CI's macOS machines are slow to start an unsigned app (two minutes isn't unusual), so CI sets a longer limit.
  const limitMs = Number(process.env.HANNAH_SMOKE_TIMEOUT_MS) > 0 ? Number(process.env.HANNAH_SMOKE_TIMEOUT_MS) : 60_000;
  const timer = setTimeout(() => {
    report(`HANNAH_SMOKE_FAIL: within ${Math.round(limitMs / 1000)} seconds the app page did not load or HannahDesktop did not answer.`);
    app.exit(1);
  }, limitMs);
  // Probe from the app page: the bridge works, the files-and-terminal plugin
  // answers, and the desktop info (tray, shortcut, update channel) is there.
  const probe = `(async () => {
    const plugin = window.Capacitor.registerPlugin("HannahDesktop");
    const result = await Promise.race([
      plugin.recentActivity(),
      new Promise((_, reject) => setTimeout(() => reject(new Error("HannahDesktop didn't answer")), 15000)),
    ]);
    if (!Array.isArray(result?.activity)) throw new Error("HannahDesktop answered unexpectedly");
    const info = await plugin.desktopInfo();
    if (!info?.shortcut?.registered) throw new Error("the Talk to HANNAH shortcut isn't registered");
    if (!info.tray) throw new Error("the tray icon is missing");
    if (!info.appIcon) throw new Error("HANNAH's app icon (assets/icon.png) is missing");
    return document.title + " channel=" + info.channel;
  })()`;
  app.on("browser-window-created", (_event, window) => {
    // The splash screen is a window too; only the app page counts.
    window.webContents.on("did-finish-load", () => {
      if (!window.webContents.getURL().startsWith("capacitor-electron://")) return;
      window.webContents.executeJavaScript(probe).then((title) => {
        clearTimeout(timer);
        report(`HANNAH_SMOKE_OK ${app.getVersion()} "${title}"`);
        app.exit(0);
      }, (error: unknown) => {
        report(`HANNAH_SMOKE_FAIL: ${error instanceof Error ? error.message : String(error)}`);
        app.exit(1);
      });
    });
    window.webContents.once("did-fail-load", (_e, code, description, url) => {
      if (!url.startsWith("capacitor-electron://")) return;
      report(`HANNAH_SMOKE_FAIL: ${code} ${description}`);
      app.exit(1);
    });
  });
}

// window.hannahOS for the System screen, on HANNAH OS (Linux) only; registered before the window opens.
installHannahOS();
createCapacitorElectronApp(config);
