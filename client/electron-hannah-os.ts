// HANNAH OS in the desktop app: the page's `window.hannahOS`, on Linux only.
//
// The page never gets Node or the socket. A preload script (assets/hannah-os-preload.cjs,
// from client/electron-hannah-os-preload.cjs) exposes two functions through the
// context bridge; they reach the two IPC handlers below, which accept calls
// only from HANNAH's own page, only for the Intelligence Service's methods,
// and only with parameters that pass hannahOSProtocol.validateCall.
// Copied to client/electron/ by scripts/prepare-electron-release.mjs.
import { app, ipcMain, session, type IpcMainInvokeEvent } from "electron";
import path from "node:path";
import { IntelligenceClient } from "./electron-hannah-os-client";
import type { BridgeAnswer } from "./src/services/hannahOSProtocol";

const APP_ORIGIN = "capacitor-electron:";

/** Only HANNAH's own page (its top frame, on the app's scheme) may use the bridge. */
function fromAppPage(event: IpcMainInvokeEvent) {
  const frame = event.senderFrame;
  if (!frame || frame !== event.sender.mainFrame) return false;
  try {
    return new URL(frame.url).protocol === APP_ORIGIN;
  } catch {
    return false;
  }
}

let installed = false;

/** Register the bridge. Call once, before the app's window is created. Does nothing off Linux. */
export function installHannahOS() {
  if (installed || process.platform !== "linux") return;
  installed = true;
  const client = new IntelligenceClient();

  ipcMain.handle("hannah-os:available", (event) => fromAppPage(event) && client.available());
  ipcMain.handle("hannah-os:call", async (event, method: unknown, params: unknown): Promise<BridgeAnswer> => {
    if (!fromAppPage(event)) return { ok: false, error: { code: "not-authorized", message: "Only HANNAH's own page can reach HANNAH OS." } };
    return client.call(method, params);
  });
  app.on("will-quit", () => client.close());

  void app.whenReady().then(() => {
    const filePath = path.join(app.getAppPath(), "assets", "hannah-os-preload.cjs");
    // An extra preload alongside the Capacitor runtime's own; it runs sandboxed with context isolation like that one.
    session.defaultSession.registerPreloadScript({ type: "frame", id: "hannah-os", filePath });
  });
}
