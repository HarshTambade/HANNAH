import { useState } from "react";
import { Copy, Stethoscope } from "lucide-react";
import { copyText } from "../../services/clipboard";
import { defaultDoctorDeps, runPilotDoctor, type DoctorReport, type DoctorStatus } from "../../services/pilot/doctor";

const STATUS: Record<DoctorStatus, { label: string; tone: string }> = {
  ok: { label: "OK", tone: "bg-emerald-50 text-emerald-800 border-emerald-200" },
  warn: { label: "Check", tone: "bg-amber-50 text-amber-900 border-amber-200" },
  fail: { label: "Problem", tone: "bg-rose-50 text-rose-800 border-rose-200" },
  skip: { label: "Not used", tone: "bg-slate-100 text-slate-600 border-slate-200" },
};

/** Settings → Pilot → Doctor: can Pilot work here, and what to change if not. Changes nothing. */
export function PilotDoctor() {
  const [report, setReport] = useState<DoctorReport | null>(null);
  const [running, setRunning] = useState(false);
  const [copied, setCopied] = useState<string | null>(null);

  const run = async () => {
    setRunning(true);
    try {
      setReport(await runPilotDoctor(defaultDoctorDeps()));
    } finally {
      setRunning(false);
    }
  };

  const problems = report?.checks.filter((check) => check.status === "fail").length ?? 0;
  const toCheck = report?.checks.filter((check) => check.status === "warn").length ?? 0;

  return (
    <div>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" onClick={() => void run()} disabled={running} className="btn-outline !py-1.5 text-xs disabled:opacity-40"><Stethoscope size={13} /> {running ? "Checking…" : "Check Pilot"}</button>
        {report && (
          <p className="text-xs text-slate-500" role="status">
            {report.ready ? "Pilot is ready" : `${problems} problem${problems === 1 ? "" : "s"}`}{toCheck ? `, ${toCheck} to check` : ""} · {new Date(report.at).toLocaleTimeString()}
          </p>
        )}
      </div>
      {report && (
        <ul className="mt-3 space-y-1.5" aria-label="Pilot doctor results">
          {report.checks.map((check) => (
            <li key={check.id} className="rounded-xl border border-slate-100 bg-white px-3 py-2 text-sm">
              <p className="flex flex-wrap items-center gap-2">
                <span className={`rounded-full border px-2 py-px text-[11px] font-semibold ${STATUS[check.status].tone}`}>{STATUS[check.status].label}</span>
                <span className="font-medium text-ink">{check.label}</span>
              </p>
              <p className="mt-1 text-slate-700">{check.detail}</p>
              {check.fix && <p className="mt-0.5 text-xs text-slate-500">{check.fix}</p>}
              {check.settingsUrl && (
                <button type="button" className="btn-outline mt-1 !py-0.5 text-[11px]" onClick={() => void copyText(check.settingsUrl!).then((ok) => setCopied(ok ? check.id : null))}>
                  <Copy size={11} /> {copied === check.id ? "Copied" : "Copy the settings link"}
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

export default PilotDoctor;
