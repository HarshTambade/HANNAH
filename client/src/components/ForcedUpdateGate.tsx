import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Capacitor } from "@capacitor/core";
import { RefreshCw } from "lucide-react";
import { checkUpdateRequirement, desktopPackage, openOutside, setForcedUpdateShowing, type UpdateStatus, type UpdateTarget } from "../services/AppUpdates";
import { hannahDesktop, type DesktopUpdateState } from "../services/DesktopFiles";
import { isNativeShell, removeServiceWorkers } from "../services/appShell";
import { liteShell } from "../services/liteShell";
import { webHref } from "../services/webHref";
import { RELEASES_URL } from "../config/project";

/**
 * A version older than the server's minVersion can't be used until it's
 * updated: a full-screen dialog with no way to close it, whose only buttons
 * update HANNAH. Newer-but-optional releases keep the dismissible notices
 * (MobileUpdateNotice, DesktopUpdateToast, PwaUpdatePrompt).
 *
 * Never blocks when the check fails, in a development build, or when the
 * running version is unknown.
 */

const CHECK_EVERY_MS = 3 * 60 * 60 * 1000;
const RELOADED_KEY = "hannah.update.reloadedFor";

type Mode = "web" | "mobile" | "desktop" | "lite";
type Checker = { mode: Mode; target: UpdateTarget; current: string };

function buildVersion() {
  return typeof __HANNAH_APP_VERSION__ === "string" ? __HANNAH_APP_VERSION__.trim() : "";
}

/** What to ask the server about, or null where nothing should ever block. */
async function resolveChecker(): Promise<Checker | null> {
  if (import.meta.env.DEV) return null;
  const platform = Capacitor.getPlatform();
  if (platform === "android" || platform === "ios") return { mode: "mobile", target: platform, current: buildVersion() };
  if (platform === "electron") {
    try {
      const info = await hannahDesktop().desktopInfo();
      const target = desktopPackage(info.platform, info.arch);
      return info.packaged && target ? { mode: "desktop", target, current: info.version } : null;
    } catch {
      return null;
    }
  }
  if (isNativeShell()) return null;
  // HANNAH Lite carries this build inside its exe: it updates with a new download, like the phone apps.
  const lite = liteShell();
  if (lite) return { mode: "lite", target: "windows-lite", current: lite.version };
  return { mode: "web", target: "web", current: buildVersion() };
}

function readReloadedFor() {
  try {
    return sessionStorage.getItem(RELOADED_KEY) || "";
  } catch {
    return "";
  }
}

function writeReloadedFor(version: string | null) {
  try {
    if (version) sessionStorage.setItem(RELOADED_KEY, version);
    else sessionStorage.removeItem(RELOADED_KEY);
  } catch {
    // Without storage the "still updating" hint just doesn't appear.
  }
}

/** Website: activate a waiting service worker, or drop the old one and its precache, then reload once. */
async function reloadIntoNewVersion() {
  const container = typeof navigator !== "undefined" ? navigator.serviceWorker : undefined;
  try {
    const registration = await container?.getRegistration();
    if (registration) {
      await registration.update().catch(() => undefined);
      const waiting = registration.waiting;
      if (waiting && container) {
        await new Promise<void>((resolve) => {
          const timer = window.setTimeout(resolve, 4000);
          container.addEventListener("controllerchange", () => { window.clearTimeout(timer); resolve(); }, { once: true });
          waiting.postMessage({ type: "SKIP_WAITING" });
        });
        window.location.reload();
        return;
      }
    }
    await removeServiceWorkers(container);
    if (typeof caches !== "undefined") {
      for (const key of await caches.keys()) if (key.startsWith("workbox-precache")) await caches.delete(key);
    }
  } catch {
    // Reload anyway; the server's no-cache index.html usually brings the new files.
  }
  window.location.reload();
}

export default function ForcedUpdateGate() {
  const [checker, setChecker] = useState<Checker | null>(null);
  const [status, setStatus] = useState<UpdateStatus | null>(null);
  const [desktop, setDesktop] = useState<DesktopUpdateState | null>(null);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [stillUpdating, setStillUpdating] = useState(false);
  const dialogRef = useRef<HTMLElement | null>(null);
  const primaryRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    let cancelled = false;
    let lastCheck = 0;
    let found: Checker | null = null;
    const check = async () => {
      if (!found || Date.now() - lastCheck < 60_000) return;
      lastCheck = Date.now();
      const answer = await checkUpdateRequirement(found.target, found.current);
      // A failed check changes nothing: it never starts a block, and an earlier answer stands.
      if (cancelled || !answer) return;
      if (answer.requirement === "required") {
        setStatus(answer);
        if (found.mode === "web") setStillUpdating(readReloadedFor() === answer.minVersion);
      } else {
        setStatus(null);
        if (found.mode === "web") writeReloadedFor(null);
      }
    };
    void resolveChecker().then((resolved) => {
      if (cancelled || !resolved) return;
      found = resolved;
      setChecker(resolved);
      void check();
    });
    const timer = window.setInterval(() => void check(), CHECK_EVERY_MS);
    const onVisible = () => { if (document.visibilityState === "visible") void check(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);

  // Desktop: follow the updater (download progress, downloaded, failed).
  useEffect(() => {
    if (checker?.mode !== "desktop" || !status) return;
    const onState = (event: Event) => setDesktop((event as CustomEvent<DesktopUpdateState>).detail ?? null);
    window.addEventListener("hannah:update-state", onState);
    void hannahDesktop().desktopInfo().then((info) => { if (info.updateState) setDesktop((current) => current ?? info.updateState ?? null); }).catch(() => undefined);
    return () => window.removeEventListener("hannah:update-state", onState);
  }, [checker?.mode, status]);

  const showing = Boolean(checker && status);

  // Keep everything else out of reach: the page behind is inert, focus starts on the main button and Tab stays in the dialog.
  useEffect(() => {
    setForcedUpdateShowing(showing);
    if (!showing) return;
    const root = document.getElementById("root");
    root?.setAttribute("inert", "");
    root?.setAttribute("aria-hidden", "true");
    const focusables = () => Array.from(dialogRef.current?.querySelectorAll<HTMLElement>("button:not([disabled]), a[href]") ?? []);
    const primary = primaryRef.current && !primaryRef.current.disabled ? primaryRef.current : null;
    (primary ?? focusables()[0])?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusables();
      if (!items.length) { event.preventDefault(); return; }
      const index = items.indexOf(document.activeElement as HTMLElement);
      const next = event.shiftKey ? (index <= 0 ? items.length - 1 : index - 1) : (index === -1 || index === items.length - 1 ? 0 : index + 1);
      event.preventDefault();
      items[next].focus();
    };
    document.addEventListener("keydown", onKey, true);
    return () => {
      document.removeEventListener("keydown", onKey, true);
      root?.removeAttribute("inert");
      root?.removeAttribute("aria-hidden");
      setForcedUpdateShowing(false);
    };
  }, [showing]);

  const installerUrl = webHref(status?.installUrl) ?? `${RELEASES_URL}/latest`;
  const notesUrl = status?.notesUrl ?? (status?.version ? `${RELEASES_URL}/tag/v${status.version}` : RELEASES_URL);

  const act = useCallback(async () => {
    if (!checker || !status) return;
    setProblem("");
    if (checker.mode === "web") {
      setBusy(true);
      writeReloadedFor(status.minVersion);
      await reloadIntoNewVersion();
      return;
    }
    if (checker.mode === "mobile") {
      if (status.installUrl) await openOutside(status.installUrl);
      return;
    }
    if (checker.mode === "lite") {
      if (!(await liteShell()?.openExternal(status.installUrl ?? "/download/windows-lite"))) setProblem("Couldn't open your browser. Download HANNAH Lite from the HANNAH website.");
      return;
    }
    setBusy(true);
    try {
      if (desktop?.state === "downloaded") {
        const result = await hannahDesktop().installUpdate();
        if (!result.installing) setProblem(result.outcome);
      } else {
        setDesktop(await hannahDesktop().downloadUpdate());
      }
    } catch {
      setDesktop({ state: "error", error: "The updater isn't available." });
    } finally {
      setBusy(false);
    }
  }, [checker, status, desktop?.state]);

  if (!checker || !status) return null;

  // "up-to-date" here means the updater can't see the required release (no update feed, another channel): use the installer.
  const desktopFailed = checker.mode === "desktop" && (desktop?.state === "error" || desktop?.state === "up-to-date");
  const downloading = checker.mode === "desktop" && (desktop?.state === "downloading" || desktop?.state === "checking");
  const percent = desktop?.state === "downloading" ? desktop.percent ?? 0 : 0;

  let primaryLabel = "Update now";
  let primaryAction: () => void = () => void act();
  if (checker.mode === "web") primaryLabel = busy ? "Reloading…" : "Reload to update";
  else if (checker.mode === "mobile" || checker.mode === "lite") primaryLabel = "Download update";
  else if (desktopFailed) { primaryLabel = "Download the installer"; primaryAction = () => window.open(installerUrl, "_blank", "noopener"); }
  else if (desktop?.state === "downloaded") primaryLabel = busy ? "Restarting…" : "Restart and update";
  else if (downloading) primaryLabel = desktop?.state === "checking" ? "Checking…" : `Downloading… ${percent}%`;
  const mobileWithoutLink = checker.mode === "mobile" && !status.installUrl;

  const dialog = (
    <div className="fixed inset-0 z-[1000] flex items-center justify-center bg-ink/70 p-6 text-ink backdrop-blur-sm">
      <section ref={dialogRef} role="alertdialog" aria-modal="true" aria-labelledby="forced-update-title" aria-describedby="forced-update-description" className="w-full max-w-md rounded-3xl border border-slate-200 bg-white p-6 shadow-soft-lg">
        <div className="flex items-center gap-3">
          <span className="flex h-10 w-10 items-center justify-center rounded-xl border border-brand-100 bg-brand-50 text-brand-700">
            <RefreshCw size={18} aria-hidden="true" />
          </span>
          <div>
            <p className="text-[9px] font-bold uppercase tracking-[0.2em] text-brand-700">Update required</p>
            <h1 id="forced-update-title" className="mt-1 font-['Manrope'] text-xl font-semibold text-ink">Update HANNAH to keep going</h1>
          </div>
        </div>
        <div id="forced-update-description" className="mt-4 space-y-2 text-[12px] leading-6 text-slate-600">
          <p>
            This version of HANNAH is no longer supported. You have <strong className="text-ink">{status.current}</strong>; version <strong className="text-ink">{status.minVersion}</strong> or newer is needed{status.version !== status.minVersion ? ` (the newest is ${status.version})` : ""}.
          </p>
          {checker.mode === "web" && <p>Reload to load the new version. Your conversations stay on this device.</p>}
          {checker.mode === "mobile" && (mobileWithoutLink ? <p>Update HANNAH from the App Store or TestFlight, then open it again.</p> : <p>Download and install the update, then open HANNAH again.</p>)}
          {checker.mode === "lite" && <p>Download the new HANNAH Lite, close this one and run the new file. Your conversations and settings stay.</p>}
          {checker.mode === "desktop" && !desktopFailed && <p>HANNAH downloads the update, then restarts into it.</p>}
          {desktopFailed && <p>The automatic update didn't work{desktop?.error ? ` (${desktop.error})` : ""}. Download the installer and run it; your data stays.</p>}
          {stillUpdating && <p role="status" className="font-semibold text-amber-700">Still updating. The new version may take a minute to reach you; try again shortly.</p>}
          {problem && <p role="status" className="font-semibold text-red-700">{problem}</p>}
        </div>
        {downloading && (
          <div className="mt-4 h-2 overflow-hidden rounded-full bg-slate-100" role="progressbar" aria-label="Update download" aria-valuemin={0} aria-valuemax={100} aria-valuenow={percent}>
            <div className="h-full bg-gradient-to-r from-brand-600 to-violet-600 transition-[width]" style={{ width: `${percent}%` }} />
          </div>
        )}
        {!mobileWithoutLink && (
          <button
            ref={primaryRef}
            type="button"
            onClick={primaryAction}
            disabled={busy || downloading}
            className="mt-6 flex w-full items-center justify-center rounded-xl bg-gradient-to-r from-brand-600 to-violet-600 px-4 py-3 text-[12px] font-bold text-white shadow-soft disabled:opacity-70"
          >
            {primaryLabel}
          </button>
        )}
        <div className="mt-3 flex flex-wrap items-center justify-center gap-x-4 gap-y-1 text-[11px]">
          <button type="button" onClick={() => void openOutside(notesUrl)} className="font-semibold text-brand-700 underline">
            What's new
          </button>
          {checker.mode === "desktop" && !desktopFailed && (
            <button type="button" onClick={() => window.open(installerUrl, "_blank", "noopener")} className="font-semibold text-slate-500 underline hover:text-ink">
              Download the installer instead
            </button>
          )}
        </div>
      </section>
    </div>
  );

  return createPortal(dialog, document.body);
}
