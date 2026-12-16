import { desktopFilesAvailable } from "../../services/DesktopFiles";

/** Pilot runs in the desktop app only: not on the web, not on phones, not in HANNAH Lite (window.__hannahLite). */
export function pilotAvailableHere(scope: { __hannahLite?: unknown } | undefined = typeof window === "undefined" ? undefined : (window as { __hannahLite?: unknown })): boolean {
  return desktopFilesAvailable() && !scope?.__hannahLite;
}
