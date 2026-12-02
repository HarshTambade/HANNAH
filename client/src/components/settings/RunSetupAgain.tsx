import { useState } from "react";
import { RotateCcw } from "lucide-react";
import { FIRST_RUN_RESET_EVENT, isFirstRunDone, resetFirstRun } from "../../services/firstRun";
import { hannahOSUnavailable, type SettingsEnvironment } from "../../services/settingsMap";

/** Settings → HANNAH OS setup: run the first-run steps (privacy, providers, local model, voice, companion) again. */
export default function RunSetupAgain({ env }: { env: SettingsEnvironment }) {
  const [message, setMessage] = useState("");
  const reason = hannahOSUnavailable(env);
  const run = () => {
    const saved = resetFirstRun();
    window.dispatchEvent(new Event(FIRST_RUN_RESET_EVENT));
    setMessage(saved ? "Setup opens again now (or the next time the app starts)." : "Setup opens again now. This device's storage is blocked, so it's only for this run.");
  };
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
