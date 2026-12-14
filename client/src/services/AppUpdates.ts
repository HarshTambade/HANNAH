/**
 * Update checks: the optional notice on Android and iOS, and the forced-update
 * check every platform makes (ForcedUpdateGate, at the end of this file).
 *
 * The desktop app updates itself (electron-updater) and the website reloads
 * into a new deploy (PwaUpdatePrompt). The phone apps carry their own copy of
 * HANNAH, so a release reaches them only when the app is updated: they ask the
 * HANNAH site for the newest published version and say when theirs is older.
 * Android downloads the new APK; iOS opens the App Store or TestFlight link.
 */
import { apiUrl } from "./api";
import { webHref } from "./webHref";

export type MobilePlatform = "android" | "ios";
export type AppUpdate = { version: string; notesUrl: string | null; installUrl: string | null };

const DISMISSED_KEY = "hannah.update.dismissed";

/** Compare dotted versions numerically (1.10.0 > 1.9.3); a pre-release suffix sorts before its release. */
export function compareVersions(a: string, b: string): number {
  const parse = (value: string) => {
    const [core, pre = ""] = String(value).trim().replace(/^v/i, "").split("-", 2);
    return { parts: core.split(".").map((part) => Number.parseInt(part, 10) || 0), pre };
  };
  const left = parse(a);
  const right = parse(b);
  for (let index = 0; index < Math.max(left.parts.length, right.parts.length); index += 1) {
    const diff = (left.parts[index] ?? 0) - (right.parts[index] ?? 0);
    if (diff) return diff > 0 ? 1 : -1;
  }
  if (left.pre === right.pre) return 0;
  if (!left.pre) return 1;
  if (!right.pre) return -1;
  return left.pre > right.pre ? 1 : -1;
}

/** Ask the site for the newest published version; null when this one is current or the check couldn't be made. */
export async function checkForAppUpdate(platform: MobilePlatform, current: string, { fetchImpl = fetch, iosStoreUrl = import.meta.env.VITE_IOS_DOWNLOAD_URL } = {}): Promise<AppUpdate | null> {
  let answer: { version?: unknown; notesUrl?: unknown; downloadUrl?: unknown };
  try {
    const response = await fetchImpl(apiUrl(`/download/${platform}/latest`), { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) return null;
    answer = await response.json();
  } catch {
    return null;
  }
  const version = typeof answer?.version === "string" ? answer.version : "";
  if (!/^\d+(\.\d+){0,3}(-[0-9A-Za-z.-]+)?$/.test(version) || compareVersions(version, current) <= 0) return null;
  // A path on the HANNAH site (/download/android), which redirects to the newest APK.
  const download = typeof answer.downloadUrl === "string" && /^\/download\/[a-z0-9-]+$/.test(answer.downloadUrl) ? apiUrl(answer.downloadUrl) : null;
  return {
    version,
    notesUrl: webHref(answer.notesUrl) ?? null,
    installUrl: platform === "ios" ? webHref(iosStoreUrl) ?? null : download,
  };
}

export function dismissedVersion(): string {
  try {
    return localStorage.getItem(DISMISSED_KEY) || "";
  } catch {
    return "";
  }
}

export function dismissVersion(version: string) {
  try {
    localStorage.setItem(DISMISSED_KEY, version);
  } catch {
    // Storage can be blocked; the notice just comes back next launch.
  }
}

// ---------- forced updates ----------
//
// The server answers, per platform, the newest version and the oldest one that
// may still run (minVersion; see server/app-version.js). Older than minVersion:
// the app shows a blocking "Update HANNAH" screen (ForcedUpdateGate). Older than
// the newest only: the dismissible notices above. Any failure, a development
// build or an unknown version never blocks.

export type UpdateRequirement = "required" | "available" | "none";
/** Desktop packages, as /download/<package> names them (server/downloads.js). */
export type DesktopPackage = "windows" | "macos-arm64" | "macos-intel" | "linux-appimage";
/** "web" asks the server it was deployed with (/api/version); the others ask for their package's newest release ("windows-lite" is HANNAH Lite, client/desktop-go). */
export type UpdateTarget = MobilePlatform | DesktopPackage | "windows-lite" | "web";
export type UpdateStatus = { requirement: UpdateRequirement; current: string; version: string; minVersion: string; notesUrl: string | null; installUrl: string | null };

const VERSION_PATTERN = /^v?\d+(\.\d+){0,3}(-[0-9A-Za-z.-]+)?$/;

/** A real release version: not empty, "dev" or a 0.0.0 placeholder. */
export function isReleaseVersion(value: unknown): value is string {
  return typeof value === "string" && VERSION_PATTERN.test(value.trim()) && compareVersions(value, "0.0.1") >= 0;
}

/** Must this version update (older than minVersion), may it (older than the newest), or neither? */
export function updateRequirement(current: unknown, latest: { version?: unknown; minVersion?: unknown } | null | undefined): UpdateRequirement {
  if (!latest || !isReleaseVersion(current) || !isReleaseVersion(latest.version)) return "none";
  if (compareVersions(latest.version, current) <= 0) return "none";
  if (isReleaseVersion(latest.minVersion) && compareVersions(current, latest.minVersion) < 0) return "required";
  return "available";
}

/** The desktop package for this computer, from Node's process.platform and process.arch. */
export function desktopPackage(platform: string | undefined, arch?: string): DesktopPackage | null {
  if (platform === "win32") return "windows";
  if (platform === "darwin") return arch === "x64" ? "macos-intel" : "macos-arm64";
  if (platform === "linux") return "linux-appimage";
  return null;
}

/** Ask the server whether this version must update; null when the check couldn't be made. */
export async function checkUpdateRequirement(target: UpdateTarget, current: string, { fetchImpl = fetch, iosStoreUrl = import.meta.env.VITE_IOS_DOWNLOAD_URL } = {}): Promise<UpdateStatus | null> {
  let answer: { version?: unknown; minVersion?: unknown; notesUrl?: unknown; downloadUrl?: unknown };
  try {
    const path = target === "web" ? "/api/version" : `/download/${target}/latest`;
    const response = await fetchImpl(apiUrl(path), { headers: { Accept: "application/json" }, cache: "no-store" });
    if (!response.ok) return null;
    answer = await response.json();
  } catch {
    return null;
  }
  if (!answer || typeof answer !== "object") return null;
  const requirement = updateRequirement(current, answer);
  const version = isReleaseVersion(answer.version) ? answer.version.trim().replace(/^v/i, "") : "";
  const minVersion = isReleaseVersion(answer.minVersion) ? answer.minVersion.trim().replace(/^v/i, "") : version;
  const download = typeof answer.downloadUrl === "string" && /^\/download\/[a-z0-9-]+$/.test(answer.downloadUrl) ? apiUrl(answer.downloadUrl) : null;
  return {
    requirement,
    current,
    version,
    minVersion,
    notesUrl: webHref(answer.notesUrl) ?? null,
    installUrl: target === "ios" ? webHref(iosStoreUrl) ?? null : target === "web" ? null : download,
  };
}

/** Open a link outside the app (the phone's browser or store); the website opens a new tab. */
export async function openOutside(url: string) {
  try {
    const { AppLauncher } = await import("@capacitor/app-launcher");
    await AppLauncher.openUrl({ url });
  } catch {
    window.open(url, "_blank", "noopener");
  }
}

// Whether the blocking screen is up, so the dismissible notices step aside.
let forcedUpdateShowing = false;
const forcedUpdateListeners = new Set<() => void>();
export function setForcedUpdateShowing(showing: boolean) {
  if (forcedUpdateShowing === showing) return;
  forcedUpdateShowing = showing;
  for (const listener of forcedUpdateListeners) listener();
}
export function isForcedUpdateShowing() {
  return forcedUpdateShowing;
}
export function subscribeForcedUpdate(listener: () => void) {
  forcedUpdateListeners.add(listener);
  return () => { forcedUpdateListeners.delete(listener); };
}
