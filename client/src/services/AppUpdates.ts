/**
 * Update check for the Android and iOS apps.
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
