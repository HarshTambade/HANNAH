/**
 * HANNAH Lite, the small Windows app (client/desktop-go: Go + WebView2), runs
 * this same web build. It behaves like the website, with two differences the
 * page needs to know about, so the shell adds window.__hannahLite before the
 * app loads (/__hannah-lite.js):
 *   - its version is the app's version, and an update is a new download
 *     (/download/windows-lite), opened in the default browser;
 *   - links that leave the app open in the default browser.
 */
export type LiteShell = {
  version: string;
  server: string;
  shell: "windows-lite";
  /** Open a link (or a path on the HANNAH server) in the default browser. */
  openExternal: (url: string) => Promise<boolean>;
};

/** The HANNAH Lite bridge, or null in a browser, the Electron app or the phone apps. */
export function liteShell(scope: { __hannahLite?: unknown } | undefined = typeof window === "undefined" ? undefined : (window as { __hannahLite?: unknown })): LiteShell | null {
  const candidate = scope?.__hannahLite as Partial<LiteShell> | undefined;
  if (!candidate || typeof candidate !== "object") return null;
  if (candidate.shell !== "windows-lite" || typeof candidate.version !== "string" || typeof candidate.openExternal !== "function") return null;
  return candidate as LiteShell;
}
