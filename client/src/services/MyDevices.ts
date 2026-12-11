/**
 * Your devices (server/account-devices.js).
 *
 * When you're signed in, this install registers itself with your account,
 * with a name ("Harsh's Mac"), its kind, platform, app version and what it
 * can do for your other devices (control this computer, place calls…), and
 * repeats that once a minute while HANNAH is open so the others can tell it's
 * online. Settings → Your devices lists them; rename one or sign it out from
 * any of them, which ends that device's session at once.
 *
 * Only what another device needs goes up: no hardware details, diagnostics,
 * wake word, perception consent, window layout or tokens.
 */
import { Capacitor } from "@capacitor/core";
import { accountRequest, AccountError } from "./Account";
import { ACCOUNT_EVENT, getAccountHint, isAccountSession } from "./api";
import { getAppVersion } from "./appInfo";
import { DeviceTasks, defaultDeviceName } from "./DeviceTasks";
import { getDesktopBridge } from "./DesktopBridge";
import { hasHannahOSBridge } from "./HannahOS";

export type DeviceKind = "web" | "desktop" | "android" | "ios" | "os";
export type Capability = "computer_control" | "files" | "phone_call" | "sms" | "camera" | "local_model" | "robot" | "browser";
export type AccountDevice = {
  id: string; name: string; kind: DeviceKind; platform: string; appVersion: string; capabilities: Capability[];
  signedIn: boolean; online: boolean; lastSeenAt: number; createdAt: number; current: boolean;
};

export const CAPABILITY_LABELS: Record<Capability, string> = {
  computer_control: "Control this computer",
  files: "Files on this computer",
  phone_call: "Phone calls",
  sms: "Text messages",
  camera: "Camera",
  local_model: "On-device AI",
  robot: "Robot",
  browser: "Web browser",
};

export const MY_DEVICES_EVENT = "hannah:my-devices";
const HEARTBEAT_MS = 60_000;

type Environment = { platform: string; userAgent: string; desktopBridge: boolean; desktopFiles: boolean; hannahOS: boolean; webGpu: boolean };

function environment(): Environment {
  const bridge = getDesktopBridge();
  const platform = Capacitor.getPlatform();
  return {
    platform,
    userAgent: typeof navigator === "undefined" ? "" : navigator.userAgent,
    // The same checks as DesktopAgent.hasDesktopBridge and DesktopFiles.desktopFilesAvailable.
    desktopBridge: Boolean(bridge && typeof bridge.confirmAction === "function" && typeof bridge.perform === "function" && typeof bridge.screenshot === "function"),
    desktopFiles: platform === "electron",
    hannahOS: hasHannahOSBridge(),
    webGpu: typeof navigator !== "undefined" && "gpu" in navigator,
  };
}

/** What kind of device this is. Exported for tests. */
export function deviceKind(env: Pick<Environment, "platform" | "hannahOS" | "desktopBridge"> = environment()): DeviceKind {
  if (env.platform === "android" || env.platform === "ios") return env.platform;
  if (env.hannahOS) return "os";
  if (env.platform === "electron" || env.desktopBridge) return "desktop";
  return "web";
}

/**
 * What this device can do for the others. Only what it really can: a phone
 * app can place calls and texts (through the dialer and composer, with the
 * person's tap), the desktop app can act on the computer when its bridge is
 * there. Exported for tests.
 */
export function detectCapabilities(env: Environment = environment()): Capability[] {
  const kind = deviceKind(env);
  const found = new Set<Capability>();
  if (kind === "android" || kind === "ios") {
    found.add("phone_call");
    found.add("sms");
    found.add("camera");
  }
  // HANNAH OS acts on its computer through the Intelligence Service (HannahOSTools.ts).
  if (kind === "os" || (kind === "desktop" && env.desktopBridge)) found.add("computer_control");
  if ((kind === "desktop" || kind === "os") && env.desktopFiles) found.add("files");
  if (kind !== "android" && kind !== "ios") found.add("browser");
  if (env.webGpu && kind !== "android" && kind !== "ios") found.add("local_model");
  return [...found].sort();
}

/** "Harsh's Mac", "Harsh's iPhone", "Harsh's Mac (Chrome)"; without a name, the plain default. Exported for tests. */
export function personalDeviceName(displayName: string, env: Pick<Environment, "platform" | "userAgent" | "hannahOS" | "desktopBridge"> = environment()) {
  const first = displayName.trim().split(/\s+/)[0]?.slice(0, 30) ?? "";
  if (!first) return defaultDeviceName(env.platform, env.userAgent);
  const owner = /s$/i.test(first) ? `${first}'` : `${first}'s`;
  const ua = env.userAgent;
  const kind = deviceKind(env);
  if (kind === "android") return `${owner} Android phone`;
  if (kind === "ios") return /iPad/i.test(ua) ? `${owner} iPad` : `${owner} iPhone`;
  if (kind === "os") return `${owner} HANNAH OS computer`;
  const computer = /Mac OS X|Macintosh/i.test(ua) ? "Mac" : /Windows/i.test(ua) ? "PC" : /Android/i.test(ua) ? "Android phone" : /iPhone|iPad|iPod/i.test(ua) ? "iPhone" : /Linux/i.test(ua) ? "Linux computer" : "computer";
  if (kind === "desktop") return `${owner} ${computer}`;
  const browser = /Edg\//.test(ua) ? "Edge" : /Firefox\//.test(ua) ? "Firefox" : /Chrome\//.test(ua) ? "Chrome" : /Safari\//.test(ua) ? "Safari" : "";
  return browser ? `${owner} ${computer} (${browser})` : `${owner} ${computer}`;
}

let devices: AccountDevice[] = [];
let registered = false;
let lastError = "";
let registering: Promise<AccountDevice | null> | null = null;

function publish() {
  try {
    window.dispatchEvent(new Event(MY_DEVICES_EVENT));
  } catch {
    // No window (tests).
  }
}

/** This install's name: whatever you called it on any device, else a personal default. */
function nameToRegister() {
  const local = DeviceTasks.device();
  const env = environment();
  // The id-only default from DeviceTasks ("Chrome on macOS") becomes "Harsh's Mac (Chrome)" for the account.
  return local.name === defaultDeviceName(env.platform, env.userAgent) ? personalDeviceName(getAccountHint()?.displayName || "", env) : local.name;
}

export const MyDevices = {
  /** The account's devices, newest first, as last fetched. */
  snapshot() {
    return { devices, registered, error: lastError };
  },
  thisId: () => DeviceTasks.device().id,
  /** The other signed-in devices that could take a request. */
  others(): AccountDevice[] {
    if (!devices.length) return [];
    const me = DeviceTasks.device().id;
    return devices.filter((device) => device.id !== me && device.signedIn);
  },
  isRegistered: () => registered,

  /** Register, or the heartbeat. Best effort; resolves to this device's record or null. */
  register(): Promise<AccountDevice | null> {
    if (!isAccountSession()) return Promise.resolve(null);
    if (registering) return registering;
    registering = (async () => {
      let local = DeviceTasks.device();
      const put = () => accountRequest<{ device: AccountDevice }>(`/api/account/devices/${encodeURIComponent(local.id)}`, {
        method: "PUT",
        body: JSON.stringify({ name: nameToRegister(), kind: deviceKind(), platform: Capacitor.getPlatform(), appVersion: getAppVersion(), capabilities: detectCapabilities() }),
      });
      try {
        let device: AccountDevice;
        try {
          ({ device } = await put());
        } catch (error) {
          // Signed in again while the old session is still live: the server
          // keeps that id for it, so this install takes a new one.
          if (!(error instanceof AccountError && error.status === 409 && error.reason === "device-id-in-use")) throw error;
          local = DeviceTasks.newIdentity();
          ({ device } = await put());
        }
        registered = true;
        lastError = "";
        // Renamed from another device: this one follows.
        if (device.name !== local.name) DeviceTasks.rename(device.name);
        devices = [device, ...devices.filter((item) => item.id !== device.id)];
        publish();
        return device;
      } catch (error) {
        registered = false;
        lastError = error instanceof Error ? error.message : String(error);
        publish();
        return null;
      } finally {
        registering = null;
      }
    })();
    return registering;
  },

  async refresh() {
    if (!isAccountSession()) {
      devices = [];
      registered = false;
      publish();
      return devices;
    }
    try {
      const result = await accountRequest<{ devices: AccountDevice[] }>("/api/account/devices");
      devices = Array.isArray(result.devices) ? result.devices : [];
      lastError = "";
    } catch (error) {
      lastError = error instanceof Error ? error.message : String(error);
    }
    publish();
    return devices;
  },

  async rename(id: string, name: string) {
    const clean = name.replace(/[\r\n]+/g, " ").trim().slice(0, 60);
    if (!clean) throw new Error("Give the device a name.");
    const { device } = await accountRequest<{ device: AccountDevice }>(`/api/account/devices/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify({ name: clean }) });
    if (id === DeviceTasks.device().id) DeviceTasks.rename(device.name);
    devices = devices.map((item) => (item.id === id ? { ...item, name: device.name } : item));
    publish();
    return device;
  },

  /** Sign a device out: its session ends now. Signing out this device signs you out here too. */
  async signOut(id: string) {
    const result = await accountRequest<{ ok: true; current: boolean }>(`/api/account/devices/${encodeURIComponent(id)}`, { method: "DELETE" });
    devices = devices.filter((item) => item.id !== id);
    publish();
    return result;
  },

  /** For tests. */
  reset() {
    devices = [];
    registered = false;
    lastError = "";
    registering = null;
  },
};

/** A 409 from the requests API meaning this install isn't (or is no longer) registered with this session. */
export function needsRegistration(error: unknown) {
  return error instanceof AccountError && error.status === 409 && error.reason === "device-unregistered";
}

let started = false;

/** Register on start and sign-in, then a heartbeat every minute while HANNAH is visible. */
export function startMyDevices() {
  if (started || typeof window === "undefined") return () => undefined;
  started = true;
  // The list comes along with each heartbeat, so HANNAH knows which devices she can hand work to.
  const beat = () => {
    if (document.visibilityState === "visible" && isAccountSession()) void MyDevices.register().then((device) => (device ? MyDevices.refresh() : undefined));
  };
  beat();
  const timer = window.setInterval(beat, HEARTBEAT_MS);
  const onAccount = () => {
    if (isAccountSession()) void MyDevices.register().then(() => MyDevices.refresh());
    else MyDevices.reset();
  };
  document.addEventListener("visibilitychange", beat);
  window.addEventListener(ACCOUNT_EVENT, onAccount);
  return () => {
    started = false;
    window.clearInterval(timer);
    document.removeEventListener("visibilitychange", beat);
    window.removeEventListener(ACCOUNT_EVENT, onAccount);
  };
}
