import { useEffect, useState, useSyncExternalStore } from "react";
import { Capacitor } from "@capacitor/core";
import { checkForAppUpdate, dismissVersion, dismissedVersion, isForcedUpdateShowing, openOutside, subscribeForcedUpdate, type AppUpdate, type MobilePlatform } from "../services/AppUpdates";

const CHECK_EVERY_MS = 6 * 60 * 60 * 1000;

/** Android and iOS: says when a newer HANNAH is published, with a button to get it. */
export default function MobileUpdateNotice() {
  const [update, setUpdate] = useState<AppUpdate | null>(null);
  // The blocking update screen (ForcedUpdateGate) says it all; no second notice under it.
  const forced = useSyncExternalStore(subscribeForcedUpdate, isForcedUpdateShowing, () => false);

  useEffect(() => {
    const platform = Capacitor.getPlatform();
    if (platform !== "android" && platform !== "ios") return;
    let cancelled = false;
    let lastCheck = 0;
    const check = async () => {
      if (Date.now() - lastCheck < 60_000) return;
      lastCheck = Date.now();
      const found = await checkForAppUpdate(platform as MobilePlatform, __HANNAH_APP_VERSION__);
      if (!cancelled && found && found.version !== dismissedVersion()) setUpdate(found);
    };
    void check();
    const timer = setInterval(() => void check(), CHECK_EVERY_MS);
    // Coming back to the app is when a person sees the notice; check then too.
    const onVisible = () => { if (document.visibilityState === "visible") void check(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, []);

  if (!update || forced) return null;
  const later = () => { dismissVersion(update.version); setUpdate(null); };

  return (
    <div role="status" className="fixed inset-x-4 bottom-[max(1.25rem,env(safe-area-inset-bottom))] z-40 mx-auto max-w-sm rounded-2xl border border-slate-200 bg-white p-4 text-slate-800 shadow-soft-lg">
      <p className="text-sm font-bold text-ink">HANNAH {update.version} is available</p>
      <p className="mt-1 text-xs text-slate-500">
        {update.installUrl ? "Update to get the latest fixes and features." : "Update HANNAH from the App Store or TestFlight to get the latest fixes and features."}
      </p>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {update.installUrl && (
          <button type="button" onClick={() => void openOutside(update.installUrl!)} className="rounded-lg bg-gradient-to-r from-brand-600 to-violet-600 px-3 py-1.5 text-xs font-bold text-white shadow-soft">
            Update
          </button>
        )}
        {update.notesUrl && (
          <button type="button" onClick={() => void openOutside(update.notesUrl!)} className="rounded-lg px-2 py-1.5 text-xs font-semibold text-brand-700 underline">
            What's new
          </button>
        )}
        <button type="button" onClick={later} className="ml-auto rounded-lg px-2 py-1.5 text-xs font-semibold text-slate-500 hover:text-ink">
          Later
        </button>
      </div>
    </div>
  );
}
