import { useEffect, useRef } from "react";
import { pilotDisclosureText } from "../../services/pilot/host";

/** Before the first frame is ever sent: what Pilot shares, and with whom. Accepted once. */
export default function DisclosureModal({ provider, onAccept, onCancel }: { provider?: string | null; onAccept: () => void; onCancel: () => void }) {
  const accept = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    accept.current?.focus();
    const onKey = (event: KeyboardEvent) => { if (event.key === "Escape") onCancel(); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onCancel]);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/50 p-4" role="dialog" aria-modal="true" aria-labelledby="pilot-disclosure-title" data-testid="pilot-disclosure">
      <div className="w-full max-w-md rounded-2xl bg-white p-5 shadow-xl">
        <h2 id="pilot-disclosure-title" className="text-base font-semibold text-ink">Before Pilot starts</h2>
        <p className="mt-2 text-sm text-slate-700">{pilotDisclosureText(provider)}</p>
        <ul className="mt-3 list-disc space-y-1 pl-5 text-xs text-slate-600">
          <li>While it runs, the status line shows where your screen goes.</li>
          <li>Private mode shares one app: everything else on the screen is blacked out.</li>
          <li>Password fields are never read or sent. Timings stay on this computer.</li>
          <li>Esc twice stops everything.</li>
        </ul>
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" onClick={onCancel} className="rounded-lg border border-slate-200 px-3 py-1.5 text-sm text-slate-700 hover:bg-slate-50">Not now</button>
          <button ref={accept} type="button" onClick={onAccept} className="rounded-lg bg-ink px-3 py-1.5 text-sm font-medium text-white">I understand, start Pilot</button>
        </div>
      </div>
    </div>
  );
}
