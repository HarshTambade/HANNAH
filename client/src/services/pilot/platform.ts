/** The computer Pilot acts on: shortcuts and risky keys differ between them. */
export type PilotPlatform = "macos" | "windows" | "linux";

/** The platform this renderer runs on, from the user agent; Linux when unknown. */
export function detectPlatform(userAgent = typeof navigator !== "undefined" ? navigator.userAgent : ""): PilotPlatform {
  if (/Mac|iPhone|iPad/i.test(userAgent)) return "macos";
  if (/Windows|Win64|Win32/i.test(userAgent)) return "windows";
  return "linux";
}

/** The shortcut modifier: Cmd on macOS, Ctrl on Windows and Linux. */
export function primaryModifier(platform: PilotPlatform): "cmd" | "ctrl" {
  return platform === "macos" ? "cmd" : "ctrl";
}
