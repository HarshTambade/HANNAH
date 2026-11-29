// HANNAH OS bridge for the app page (Linux desktop app only). Registered by
// electron-hannah-os.ts as a sandboxed, context-isolated preload; copied to
// client/electron/assets/hannah-os-preload.cjs by scripts/prepare-electron-release.mjs.
// The page gets two functions and nothing else: no ipcRenderer, no Node.
const { contextBridge, ipcRenderer } = require("electron");

if (process.platform === "linux" && window.top === window && window.location.protocol === "capacitor-electron:") {
  contextBridge.exposeInMainWorld("hannahOS", {
    /** Whether the Intelligence Service's socket is there for this user. */
    available: () => ipcRenderer.invoke("hannah-os:available").then((value) => value === true, () => false),
    /** One call: resolves to { ok: true, result } or { ok: false, error: { code, message, data? } }. */
    call: (method, params) => ipcRenderer.invoke("hannah-os:call", typeof method === "string" ? method : "", params ?? {}),
  });
}
