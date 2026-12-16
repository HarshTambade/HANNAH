import type { PilotTiming } from "../../services/pilot/protocol";
import { formatMs, TIMING_COLUMNS } from "./pilotUi";

/** The six clocks of recent actions (localStorage `hannah.pilot.timings`, kept on this device only). */
export default function RecentRuns({ timings }: { timings: PilotTiming[] }) {
  return (
    <section aria-labelledby="pilot-timings-title" className="space-y-2">
      <div>
        <h3 id="pilot-timings-title" className="text-sm font-semibold text-ink">Recent runs</h3>
        <p className="mt-1 text-xs text-slate-500">How long each step of recent actions took. Kept on this computer only.</p>
      </div>
      {timings.length ? (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="text-slate-500">
              <tr>
                <th scope="col" className="py-1 pr-3 font-medium">When</th>
                <th scope="col" className="py-1 pr-3 font-medium">Command</th>
                {TIMING_COLUMNS.map(([, label]) => <th key={label} scope="col" className="py-1 pr-3 text-right font-medium">{label}</th>)}
              </tr>
            </thead>
            <tbody className="text-slate-700">
              {timings.map((timing) => (
                <tr key={timing.id} className="border-t border-slate-100">
                  <td className="py-1 pr-3 whitespace-nowrap">{timing.at ? new Date(timing.at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "—"}</td>
                  <td className="py-1 pr-3 font-mono">{timing.command}</td>
                  {TIMING_COLUMNS.map(([key]) => <td key={key} className="py-1 pr-3 text-right tabular-nums">{formatMs(timing[key])}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="text-xs text-slate-500">No runs yet.</p>}
    </section>
  );
}
