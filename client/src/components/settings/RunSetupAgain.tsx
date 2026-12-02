import { useState, useSyncExternalStore } from "react";
import { RotateCcw } from "lucide-react";
import { FIRST_RUN_NOT_MOUNTED, isFirstRunDone, isFirstRunMounted, requestFirstRunAgain, subscribeFirstRunMount } from "../../services/firstRun";
import { hannahOSUnavailable, type SettingsEnvironment } from "../../services/settingsMap";

/** Why "Run setup again" can't work here, or null when it can. */
export function runSetupAgainUnavailable(env: SettingsEnvironment, mounted: boolean): string | null {
  return hannahOSUnavailable(env) ?? (mounted ? null : FIRST_RUN_NOT_MOUNTED);
}

/**
 * Settings → HANNAH OS setup: run the first-run steps (privacy, providers, local
 * model, voice, companion) again. Works only while a HannahOSFirstRun is
 * mounted in the app to hear the request; otherwise it says it isn't in this build.
 */
export default function RunSetupAgain({ env }: { env: SettingsEnvironment }) {
  const [message, setMessage] = useState("");
  const mounted = useSyncExternalStore(subscribeFirstRunMount, isFirstRunMounted, isFirstRunMounted);
  const reason = runSetupAgainUnavailable(env, mounted);
  const run = () => setMessage(requestFirstRunAgain(window).message);
  return (
    <div className="text-sm">
      {reason ? (
        <p className="text-slate-600"><span className="font-semibold">Unavailable:</span> {reason}</p>
      ) : (
        <p className="text-slate-600">{isFirstRunDone() ? "Setup was finished or skipped on this computer." : "Setup hasn't been finished on this computer yet."}</p>
      )}
      <button type="button" disabled={Boolean(reason)} onClick={run} className="btn-outline mt-3 !py-1.5 text-xs disabled:opacity-40"><RotateCcw size={13} /> Run setup again</button>
      {message && <p role="status" className="mt-2 text-xs text-slate-600">{message}</p>}
    </div>
  );
}
