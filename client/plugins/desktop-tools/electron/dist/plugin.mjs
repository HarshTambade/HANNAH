// Electron side of the HannahDesktop Capacitor plugin. One instance lives in
// the main process; the web page reaches only the methods in BRIDGED_METHODS.
// Native dialogs come from here, so web content can't fake an approval.
import { app, BrowserWindow, desktopCapturer, dialog, globalShortcut, Notification, powerMonitor, safeStorage, screen, session, shell, systemPreferences } from "electron";
import { execFile } from "node:child_process";
import { promises as fsp } from "node:fs";
import os from "node:os";
import path from "node:path";
import { createAppLauncher } from "./apps.mjs";
import { createPageLoader } from "./browse.mjs";
import { createBrowser, createPdfRenderer } from "./browser.mjs";
import { BRIDGED_METHODS, createDesktopTools } from "./core.mjs";
import { createPlatformAdapter, WINDOWS_NATIVE_HELPER } from "./control.mjs";
// HANNAH Pilot: overlay, confirmation pill, talk shortcut, Esc twice and takeover (pilot-host.mjs).
import { createPilotHost, PILOT_HOST_METHODS } from "./pilot-host.mjs";
// HANNAH Pilot over MCP (pilot-mcp.mjs): off until turned on in Settings → Pilot → MCP.
import { createPageBridge, createPilotMcp } from "./pilot-mcp.mjs";

// The macOS control helper ships unpacked next to the app archive (it can't run from inside app.asar).
const controlHelper = () => path.join(app.getAppPath().replace(/app\.asar$/, "app.asar.unpacked"), "assets", "hannah-control");
// The Linux AT-SPI helper is a Python script electron-builder copies to the resources folder (extraResources);
// a development copy runs it from the source tree (client/native/linux-control, next to client/electron).
const linuxControlHelper = () => (app.isPackaged
  ? path.join(process.resourcesPath, "linux-control", "hannah_atspi_control.py")
  : path.resolve(app.getAppPath(), "..", "native", "linux-control", "hannah_atspi_control.py"));
// The Windows UI Automation helper is a PowerShell script, shipped the same way (resources/windows-control/).
const windowsControlHelper = () => (app.isPackaged
  ? path.join(process.resourcesPath, "windows-control", "hannah_uia_control.ps1")
  : path.resolve(app.getAppPath(), "..", "native", "windows-control", "hannah_uia_control.ps1"));
// Its native replacement, hannah-control.exe (built from client/native/windows-control-go), sits next to it;
// without it (a development copy that didn't build it) the PowerShell helper does everything.
const windowsNativeControlHelper = () => path.join(path.dirname(windowsControlHelper()), WINDOWS_NATIVE_HELPER);
const platformControlHelper = () => (process.platform === "darwin" ? controlHelper() : process.platform === "linux" ? linuxControlHelper() : process.platform === "win32" ? windowsControlHelper() : undefined);
const STOP_SHORTCUT = process.platform === "darwin" ? "Control+Option+Shift+Escape" : "Ctrl+Alt+Shift+Escape";

const parentWindow = () => BrowserWindow.getFocusedWindow() ?? BrowserWindow.getAllWindows()[0];
const LOGIN_FLAG = "--hannah-login";
const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
// Pilot: the host, and the display the latest screenshot showed (Pilot maps its pixels to the screen).
let pilotHost = null;
let lastCaptureDisplay = null;

function screenPermission() {
  if (process.platform !== "darwin") return "granted";
  return systemPreferences.getMediaAccessStatus("screen");
}

/**
 * One screenshot of the display the pointer is on, as a JPEG no larger than
 * 1568 px on its long side. HANNAH's own windows are hidden for a moment so
 * the picture shows what you're looking at, not the chat.
 */
async function captureScreen() {
  // Denied or restricted: don't try (macOS answers with an error, not a picture).
  // Not determined: trying is what makes macOS ask.
  const before = screenPermission();
  if (before === "denied" || before === "restricted") return { permission: before };
  const display = screen.getDisplayNearestPoint(screen.getCursorScreenPoint());
  lastCaptureDisplay = display;
  const { width, height } = display.size;
  const scale = Math.min(1, 1568 / Math.max(width, height));
  const thumbnailSize = { width: Math.round(width * scale), height: Math.round(height * scale) };
  const ours = BrowserWindow.getAllWindows().filter((window) => window.isVisible() && !window.isMinimized() && !pilotHost?.keepsVisibleDuringCapture(window));
  const focused = BrowserWindow.getFocusedWindow();
  const ownSources = new Set(BrowserWindow.getAllWindows().map((window) => { try { return window.getMediaSourceId(); } catch { return ""; } }));
  ours.forEach((window) => window.hide());
  try {
    if (ours.length) await wait(350);
    let sources;
    try {
      sources = await desktopCapturer.getSources({ types: ["screen"], thumbnailSize });
    } catch {
      return { permission: screenPermission() === "granted" ? "unavailable" : screenPermission() };
    }
    const source = sources.find((item) => item.display_id === String(display.id)) ?? sources[0];
    const windows = await desktopCapturer.getSources({ types: ["window"], thumbnailSize: { width: 0, height: 0 } }).catch(() => []);
    if (screenPermission() !== "granted" || !source || source.thumbnail.isEmpty()) return { permission: screenPermission() === "granted" ? "unavailable" : screenPermission() };
    const image = source.thumbnail.toJPEG(72).toString("base64");
    const names = windows.filter((item) => !ownSources.has(item.id) && item.name && item.name !== "HANNAH").map((item) => item.name.slice(0, 160));
    return { permission: "granted", image, mediaType: "image/jpeg", width: thumbnailSize.width, height: thumbnailSize.height, windows: [...new Set(names)] };
  } finally {
    ours.forEach((window) => (window === focused ? window.show() : window.showInactive()));
  }
}

// Start at login. macOS and Windows use the system's login items; Linux uses
// an XDG autostart entry (~/.config/autostart), the documented mechanism.
const linuxAutostart = () => path.join(process.env.XDG_CONFIG_HOME || path.join(os.homedir(), ".config"), "autostart", "hannah.desktop");
const devLoginItemBlocked = () => !app.isPackaged && process.env.HANNAH_ALLOW_DEV_LOGIN_ITEM !== "1";
const loginItem = {
  async get() {
    if (process.platform === "linux") {
      const exists = await fsp.access(linuxAutostart()).then(() => true, () => false);
      return { openAtLogin: exists, status: exists ? "enabled" : "not-registered", where: linuxAutostart() };
    }
    const settings = app.getLoginItemSettings({ args: [LOGIN_FLAG] });
    return { openAtLogin: settings.openAtLogin, status: settings.status ?? (settings.openAtLogin ? "enabled" : "not-registered"), where: process.platform === "darwin" ? "System Settings → General → Login Items" : "Settings → Apps → Startup" };
  },
  async set(enabled) {
    if (enabled && devLoginItemBlocked()) throw new Error("Starting at login works in the installed HANNAH app, not a development copy.");
    if (process.platform === "linux") {
      if (!enabled) { await fsp.rm(linuxAutostart(), { force: true }); return; }
      const exec = process.env.APPIMAGE || process.execPath;
      const quoted = `"${exec.replace(/(["`$\\])/g, "\\$1")}"`;
      await fsp.mkdir(path.dirname(linuxAutostart()), { recursive: true });
      await fsp.writeFile(linuxAutostart(), `[Desktop Entry]\nType=Application\nName=HANNAH\nComment=Starts HANNAH and your startup routine\nExec=${quoted} ${LOGIN_FLAG}\nX-GNOME-Autostart-enabled=true\n`, { mode: 0o644 });
      return;
    }
    app.setLoginItemSettings({ openAtLogin: enabled, args: [LOGIN_FLAG] });
  },
};

// Tokens and environment variables of the person's MCP servers (mcp.mjs), sealed with the system keychain.
// On Linux without a keyring Electron falls back to a fixed key ("basic_text"), which isn't secret, so that counts as unavailable.
const mcpSecrets = {
  available: () => safeStorage.isEncryptionAvailable() && (process.platform !== "linux" || safeStorage.getSelectedStorageBackend?.() !== "basic_text"),
  seal: (text) => safeStorage.encryptString(text).toString("base64"),
  open: (sealed) => safeStorage.decryptString(Buffer.from(sealed, "base64")),
};

const launchedAtLogin = () => process.argv.includes(LOGIN_FLAG) || (process.platform === "darwin" && app.getLoginItemSettings().wasOpenedAtLogin === true);

class HannahDesktopImpl {
  constructor(context) {
    this.context = context;
    this.tools = null;
  }

  async load() {
    // Computer control (control.mjs): the platform adapter. Linux and Windows: used only when the helper
    // file is there; otherwise control reports that it's unavailable.
    const controlAdapter = createPlatformAdapter({
      platform: process.platform,
      helperPath: platformControlHelper(),
      ...(process.platform === "win32" ? { nativeHelperPath: windowsNativeControlHelper() } : {}),
    });
    this.tools = createDesktopTools({
      storePath: path.join(app.getPath("userData"), "desktop-access.json"),
      chooseFolder: async () => {
        const result = await dialog.showOpenDialog(parentWindow(), {
          title: "Choose a folder for HANNAH",
          buttonLabel: "Share with HANNAH",
          properties: ["openDirectory", "createDirectory"],
        });
        return result.canceled ? null : result.filePaths[0] ?? null;
      },
      confirm: async ({ title, message, detail, buttons }) => {
        const result = await dialog.showMessageBox(parentWindow(), {
          type: "warning",
          title,
          message,
          detail,
          buttons,
          defaultId: buttons.length - 1,
          cancelId: buttons.length - 1,
          noLink: true,
        });
        return result.response;
      },
      // Workflow page reads: a hidden, signed-out window (browse.mjs).
      loadPage: createPageLoader({ BrowserWindow, session }),
      reveal: async (folder) => {
        const error = await shell.openPath(folder);
        if (error) throw new Error(error);
      },
      screenPermission,
      captureScreen,
      onScreenSession: (state) => globalThis.__hannahMain?.setScreenIndicator?.(state),
      // Computer control: the platform adapter (above), its task history, and the menu bar indicator.
      control: controlAdapter,
      controlStorePath: path.join(app.getPath("userData"), "control-tasks.json"),
      ownPid: process.pid,
      stopShortcut: STOP_SHORTCUT,
      onControlSession: (state) => globalThis.__hannahMain?.setControlIndicator?.(state),
      // Autopilot (policy.mjs): the menu bar shows it with a Stop item while it runs.
      onAutopilot: (state) => globalThis.__hannahMain?.setAutopilotIndicator?.(state),
      // "Hey HANNAH": keep the app's windows running while hidden, and show it in the menu bar.
      setBackgroundListening: (on) => { for (const window of BrowserWindow.getAllWindows()) if (!window.isDestroyed()) window.webContents.setBackgroundThrottling(!on); },
      onWakeListening: (state) => globalThis.__hannahMain?.setWakeIndicator?.(state),
      openScreenSettings: async () => {
        if (process.platform === "darwin") await shell.openExternal("x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture");
      },
      apps: createAppLauncher({
        platform: process.platform,
        home: os.homedir(),
        env: process.env,
        readShortcut: process.platform === "win32" ? (file) => shell.readShortcutLink(file) : undefined,
        openPath: (file) => shell.openPath(file),
      }),
      loginItem,
      // HANNAH's visible, signed-out browser, and PDFs printed with scripts and network off.
      browser: createBrowser({ BrowserWindow, session }),
      renderPdf: createPdfRenderer({ BrowserWindow, session }),
      openUrl: (url) => shell.openExternal(url),
      notify: ({ title, body }) => { if (Notification.isSupported()) new Notification({ title, body }).show(); },
      // MCP servers the person added: local ones run as child processes of this app and stop when it quits.
      // Their calls go through the same policy and autopilot as everything else (no MCP autopilot of their own).
      mcpStorePath: path.join(app.getPath("userData"), "mcp-servers.json"),
      secrets: mcpSecrets,
    });
    // The Windows control helper keeps running between requests: it stops with the app.
    app.on("will-quit", () => { void this.tools.closeMcpServers(); controlAdapter.close?.(); });
    // HANNAH Pilot (pilot-host.mjs): screenshots go through the same consented captureScreen as everything else.
    this.pilot = createPilotHost({
      BrowserWindow, globalShortcut, screen, platform: process.platform,
      tell: (event, detail) => globalThis.__hannahMain?.tellPage?.(event, detail),
      captureScreen: (options) => this.tools.captureScreen(options),
      lastCaptureDisplay: () => lastCaptureDisplay,
      readInputSources: () => new Promise((resolve) => execFile("/usr/bin/defaults", ["read", "com.apple.HIToolbox", "AppleEnabledInputSources"], { timeout: 3000 }, (error, stdout) => resolve(error ? "" : String(stdout)))),
    });
    pilotHost = this.pilot;
    globalThis.__hannahPilot = this.pilot;
    app.on("will-quit", () => this.pilot.close());
    // The tray menu (main.ts) can stop or pause screen viewing.
    globalThis.__hannahDesktopTools = this.tools;
    // HANNAH Pilot over MCP: requests go to the app page (src/services/pilot/mcpBridge.ts); acting calls are remote requests in the policy.
    this.pilotMcpBridge = createPageBridge({ send: sendToAppPage });
    this.pilotMcp = createPilotMcp({ storePath: path.join(app.getPath("userData"), "pilot-mcp.json"), bridge: this.pilotMcpBridge, policy: this.tools, log: (line) => console.error(line) });
    void this.pilotMcp.load().catch((error) => console.error("HANNAH Pilot MCP didn't start:", error?.message ?? error));
    app.on("will-quit", () => { void this.pilotMcp.close(); });
    // Autopilot never outlives the person's attention: it ends when the screen
    // locks, the computer sleeps or HANNAH quits (and it's never saved).
    const endAutopilot = (reason) => () => { void this.tools.stopAutopilot({ reason }).catch(() => undefined); };
    powerMonitor.on("lock-screen", endAutopilot("lock-screen"));
    powerMonitor.on("suspend", endAutopilot("suspend"));
    app.on("before-quit", endAutopilot("quit"));
    if (launchedAtLogin()) {
      // Let the desktop settle before opening apps.
      setTimeout(() => { void this.tools.runStartupRoutine({ trigger: "login" }).catch((error) => console.error("HANNAH's startup routine failed:", error?.message ?? error)); }, 5000);
    }
  }
}

for (const method of BRIDGED_METHODS) {
  HannahDesktopImpl.prototype[method] = function bridged(options) {
    return this.tools[method](options ?? {});
  };
}

// HANNAH Pilot over MCP: one request at a time to the app page, as a window event its bridge listens for.
function sendToAppPage(payload) {
  const page = BrowserWindow.getAllWindows().find((window) => !window.isDestroyed() && window.webContents.getURL().startsWith("capacitor-electron://"));
  if (!page) return false;
  void page.webContents.executeJavaScript(`window.dispatchEvent(new CustomEvent("hannah:pilot-mcp-request", { detail: ${JSON.stringify(payload)} }))`).catch(() => undefined);
  return true;
}
HannahDesktopImpl.prototype.pilotMcpStatus = async function pilotMcpStatus() { return this.pilotMcp.status(); };
HannahDesktopImpl.prototype.pilotMcpConfigure = async function pilotMcpConfigure(options) { return this.pilotMcp.configure({ enabled: options?.enabled, port: options?.port }); };
HannahDesktopImpl.prototype.pilotMcpToken = async function pilotMcpToken() { return this.pilotMcp.token(); };
HannahDesktopImpl.prototype.pilotMcpRotateToken = async function pilotMcpRotateToken() { return this.pilotMcp.rotateToken(); };
HannahDesktopImpl.prototype.pilotMcpReady = async function pilotMcpReady(options) { return this.pilotMcpBridge.setReady(options?.ready !== false); };
HannahDesktopImpl.prototype.pilotMcpRespond = async function pilotMcpRespond(options) { return this.pilotMcpBridge.respond(options ?? {}); };
const PILOT_MCP_METHODS = ["pilotMcpStatus", "pilotMcpConfigure", "pilotMcpToken", "pilotMcpRotateToken", "pilotMcpReady", "pilotMcpRespond"];

// The desktop app itself (main.ts): update channel, update checks, tray and shortcut state.
const main = () => globalThis.__hannahMain ?? null;
HannahDesktopImpl.prototype.desktopInfo = async function desktopInfo() {
  const api = main();
  if (!api) throw new Error("The desktop app isn't available.");
  return api.desktopInfo();
};
HannahDesktopImpl.prototype.setUpdateChannel = async function setUpdateChannel(options) {
  const api = main();
  if (!api) throw new Error("The desktop app isn't available.");
  return api.setUpdateChannel(options?.channel);
};
HannahDesktopImpl.prototype.checkForUpdates = async function checkForUpdates() {
  const api = main();
  if (!api) throw new Error("The desktop app isn't available.");
  return api.checkForUpdates();
};
HannahDesktopImpl.prototype.installUpdate = async function installUpdate() {
  const api = main();
  if (!api?.installUpdate) throw new Error("The desktop app isn't available.");
  return api.installUpdate();
};
HannahDesktopImpl.prototype.downloadUpdate = async function downloadUpdate() {
  const api = main();
  if (!api?.downloadUpdate) throw new Error("The desktop app isn't available.");
  return api.downloadUpdate();
};
const DESKTOP_METHODS = ["desktopInfo", "setUpdateChannel", "checkForUpdates", "downloadUpdate", "installUpdate"];

// HANNAH Pilot's host methods (pilot-host.mjs).
for (const method of PILOT_HOST_METHODS) {
  HannahDesktopImpl.prototype[method] = function pilot(options) {
    return this.pilot[method](options ?? {});
  };
}

HannahDesktopImpl.__capacitorElectronPlugin = { name: "HannahDesktop", methods: [...BRIDGED_METHODS, ...DESKTOP_METHODS, ...PILOT_HOST_METHODS, ...PILOT_MCP_METHODS] };

export { HannahDesktopImpl as HannahDesktop };
