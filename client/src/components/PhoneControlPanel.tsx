import { useCallback, useEffect, useState } from "react";
import { Hand, OctagonX, Settings2 } from "lucide-react";
import { hannahControl, phoneControlAvailable, type PhoneControlLogEntry, type PhoneControlMode, type PhoneControlState } from "../services/PhoneControl";

type ViewProps = {
  state: PhoneControlState | null;
  entries: PhoneControlLogEntry[];
  error: string;
  onOpenSettings: () => void;
  onMode: (mode: PhoneControlMode) => void;
  onStop: () => void;
};

/** What the panel shows, without the native plugin. Exported for tests. */
export function PhoneControlView({ state, entries, error, onOpenSettings, onMode, onStop }: ViewProps) {
  return (
    <div className="mt-5 space-y-3 rounded-2xl border border-slate-200 bg-white p-4" aria-label="Phone control">
      <div>
        <p className="flex items-center gap-2 text-sm font-semibold text-ink"><Hand size={15} /> Phone control</p>
        <p className="mt-1 text-xs leading-5 text-slate-600">Let HANNAH use your apps for a task you ask for: read the screen, tap, type, scroll and open apps. Each time, you agree in a dialog first, and a notification with Stop stays up while she works. She never acts in banking, payment, password or authenticator apps, on security settings, or on code, PIN and CAPTCHA screens, and always asks before paying, buying or deleting.</p>
      </div>

      {state && !state.enabled && (
        <div className="rounded-xl bg-amber-50 px-3 py-2 text-sm text-amber-900">
          <p>Phone control is off in Android's Accessibility settings. Turn on <strong>HANNAH phone control</strong> there; you can turn it off again the same way.</p>
          <button type="button" className="btn-outline mt-2" onClick={onOpenSettings}><Settings2 size={14} /> Open Accessibility settings</button>
        </div>
      )}

      {state?.enabled && (
        <fieldset className="space-y-2">
          <legend className="text-xs font-semibold text-slate-700">While HANNAH uses your phone</legend>
          <label className="flex items-start gap-2 text-sm">
            <input type="radio" name="phone-control-mode" className="mt-1" checked={state.mode === "ask"} onChange={() => onMode("ask")} />
            <span><span className="font-medium text-ink">Ask before risky steps</span><span className="block text-xs text-slate-500">Opening an app, the first typing in each app, and buttons that send, post or change something.</span></span>
          </label>
          <label className="flex items-start gap-2 text-sm">
            <input type="radio" name="phone-control-mode" className="mt-1" checked={state.mode === "autopilot"} onChange={() => onMode("autopilot")} />
            <span><span className="font-medium text-ink">Autopilot</span><span className="block text-xs text-slate-500">No questions for ordinary steps. Paying, buying, deleting and Settings still ask. Android asks you to confirm.</span></span>
          </label>
        </fieldset>
      )}

      {state?.active && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-violet-200 bg-violet-50 px-3 py-2 text-sm text-violet-900">
          <span>Using your phone{state.reason ? ` for “${state.reason}”` : ""}{state.sessionMode === "autopilot" ? " · autopilot" : ""}{typeof state.remainingMs === "number" ? ` · ${Math.max(1, Math.round(state.remainingMs / 60_000))} min left` : ""}</span>
          <button type="button" className="btn-outline text-rose-700" onClick={onStop}><OctagonX size={14} /> Stop</button>
        </div>
      )}

      {entries.length > 0 && (
        <ul className="max-h-60 space-y-1 overflow-y-auto text-xs text-slate-600" aria-label="What HANNAH did on this phone">
          {entries.map((entry, index) => (
            <li key={`${entry.at}-${index}`}>
              {new Date(entry.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })} · {entry.action}{entry.target ? ` “${entry.target}”` : ""}{entry.app ? ` in ${entry.app}` : ""} · {entry.status}
            </li>
          ))}
        </ul>
      )}

      {error && <p role="alert" className="rounded-xl bg-rose-50 px-3 py-2 text-sm text-rose-800">{error}</p>}
    </div>
  );
}

/**
 * Settings → Phone → Phone control (the Android sideload build only): turn
 * the accessibility service on, choose ask or autopilot, stop a session, and
 * see every step HANNAH took. Turning autopilot on and starting a session are
 * confirmed in native dialogs; this page can only ask for them.
 */
export default function PhoneControlPanel() {
  const [state, setState] = useState<PhoneControlState | null>(null);
  const [entries, setEntries] = useState<PhoneControlLogEntry[]>([]);
  const [error, setError] = useState("");
  const available = phoneControlAvailable();

  const refresh = useCallback(async () => {
    try {
      const plugin = hannahControl();
      const [status, log] = await Promise.all([plugin.status(), plugin.log()]);
      setState(status);
      setEntries(log.entries);
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : "Phone control isn't answering.");
    }
  }, []);

  useEffect(() => {
    if (!available) return;
    void refresh();
    const listener = hannahControl().addListener("state", () => void refresh());
    // Coming back from Android's Accessibility settings.
    const onVisible = () => { if (document.visibilityState === "visible") void refresh(); };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      void listener.then((handle) => handle.remove());
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [available, refresh]);

  if (!available) return null;

  const run = (task: () => Promise<unknown>) => {
    setError("");
    void task().catch((cause) => setError(cause instanceof Error ? cause.message : "That didn't work.")).finally(() => void refresh());
  };

  return (
    <PhoneControlView
      state={state}
      entries={entries}
      error={error}
      onOpenSettings={() => run(() => hannahControl().openSettings())}
      onMode={(mode) => run(() => hannahControl().setMode({ mode }))}
      onStop={() => run(() => hannahControl().stop())}
    />
  );
}
