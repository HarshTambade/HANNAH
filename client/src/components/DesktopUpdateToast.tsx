import { useEffect, useState } from "react";
import { hannahDesktop } from "../services/DesktopFiles";

type UpdateDetail = { version?: string; channel?: string; releaseNotesUrl?: string };

/** The desktop app downloaded an update: say which version and where its notes are. */
export default function DesktopUpdateToast() {
  const [update, setUpdate] = useState<UpdateDetail | null>(null);
  const [restarting, setRestarting] = useState(false);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    const handler = (event: Event) => setUpdate((event as CustomEvent<UpdateDetail>).detail ?? {});
    window.addEventListener("hannah:update-available", handler);
    return () => window.removeEventListener("hannah:update-available", handler);
  }, []);

  if (!update) return null;

  const restart = async () => {
    setRestarting(true);
    setProblem("");
    try {
      const result = await hannahDesktop().installUpdate();
      if (!result.installing) { setProblem(result.outcome); setRestarting(false); }
    } catch {
      setProblem("Couldn't restart. The update installs when you quit HANNAH.");
      setRestarting(false);
    }
  };

  return (
    <div role="status" className="fixed bottom-5 left-1/2 z-40 flex -translate-x-1/2 items-center gap-3 rounded-2xl border border-slate-200 bg-white px-4 py-3 text-sm text-ink shadow-soft-lg backdrop-blur-sm">
      <span>HANNAH {update.version ?? ""}{update.channel === "beta" ? " (beta)" : ""} is downloaded and installs when you quit.</span>
      <button type="button" onClick={() => void restart()} disabled={restarting} className="rounded-lg bg-gradient-to-r from-brand-600 to-violet-600 px-3 py-1.5 text-xs font-bold text-white shadow-soft disabled:opacity-60">{restarting ? "Restarting…" : "Restart now"}</button>
      {problem && <span className="text-xs text-red-700">{problem}</span>}
      {update.releaseNotesUrl && <a href={update.releaseNotesUrl} target="_blank" rel="noreferrer" className="font-semibold text-brand-700 underline">What's new</a>}
      <button type="button" onClick={() => setUpdate(null)} className="text-slate-500 hover:text-ink" aria-label="Dismiss">×</button>
    </div>
  );
}
