import { Gauge } from "lucide-react";
import { formatValue } from "../../services/HannahOS";
import type { CardResult, ResourcesSnapshot } from "../../services/desktopHome";
import { HomeCard, relativeTime } from "./HomeCard";

function Meter({ label, percent, detail }: { label: string; percent: number | null; detail: string }) {
  const value = percent === null ? null : Math.max(0, Math.min(100, percent));
  return (
    <div>
      <div className="flex items-baseline justify-between gap-2 text-xs">
        <span className="font-medium text-slate-700">{label}</span>
        <span className="tabular-nums text-ink">{value === null ? "not measurable" : `${Math.round(value)}%`}</span>
      </div>
      {value !== null && (
        <div className="mt-1 h-1.5 overflow-hidden rounded-full bg-[#dfe5f3]" role="meter" aria-label={label} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(value)}>
          <div className={`h-full rounded-full ${value >= 90 ? "bg-rose-500" : value >= 75 ? "bg-amber-500" : "bg-[#2a78d6]"}`} style={{ width: `${value}%` }} />
        </div>
      )}
      {detail && <p className="mt-0.5 text-[11px] text-slate-500">{detail}</p>}
    </div>
  );
}

/** Live resources from HANNAH OS system.summary; unmeasured values say so instead of showing zero. */
export function ResourcesCard({ result, busy, onRefresh, onOpenSystem }: { result: CardResult<ResourcesSnapshot> | null; busy: boolean; onRefresh: () => void; onOpenSystem?: () => void }) {
  return (
    <HomeCard id="resources" title="Resources" icon={<Gauge size={16} aria-hidden="true" />} result={result} busy={busy} onRefresh={onRefresh}
      action={onOpenSystem && result?.state === "ok" ? <button type="button" onClick={onOpenSystem} className="btn-ghost text-xs">Details</button> : undefined}>
      {(data) => (
        <div className="space-y-3">
          <Meter label="CPU load" percent={data.cpu?.loadPercent ?? null}
            detail={data.cpu ? `${data.cpu.count ?? "?"} CPU${data.cpu.count === 1 ? "" : "s"}${data.cpu.load1 !== null ? ` · 1-min load ${data.cpu.load1}` : ""}` : ""} />
          <Meter label="Memory" percent={data.memory?.usedPercent ?? null}
            detail={data.memory && data.memory.totalBytes !== null ? `${formatValue("usedBytes", data.memory.usedBytes)} of ${formatValue("totalBytes", data.memory.totalBytes)}` : ""} />
          <Meter label={`Storage${data.disk ? ` (${data.disk.path})` : ""}`} percent={data.disk?.usedPercent ?? null}
            detail={data.disk && data.disk.totalBytes !== null ? `${formatValue("usedBytes", data.disk.usedBytes)} of ${formatValue("totalBytes", data.disk.totalBytes)}` : ""} />
          <dl className="grid grid-cols-2 gap-2 text-xs">
            <div className="rounded-xl bg-slate-50 px-3 py-2">
              <dt className="text-slate-500">Battery</dt>
              <dd className="mt-0.5 font-medium text-ink">{data.battery ? `${data.battery.percent === null ? "not measurable" : `${data.battery.percent}%`}${data.battery.status ? ` · ${data.battery.status}` : ""}` : "none measured"}</dd>
            </div>
            <div className="rounded-xl bg-slate-50 px-3 py-2">
              <dt className="text-slate-500">Hottest sensor</dt>
              <dd className="mt-0.5 font-medium text-ink">{data.hottest ? `${formatValue("celsius", data.hottest.celsius)} · ${data.hottest.label}` : "not measurable"}</dd>
            </div>
          </dl>
          <p className="text-[11px] text-slate-500">
            Measured by HANNAH OS{data.hostname ? ` on ${data.hostname}` : ""} {relativeTime(data.measuredAt)}.
            {data.notMeasured.length > 0 && <> {data.notMeasured.length} reading{data.notMeasured.length === 1 ? " wasn't" : "s weren't"} measurable.</>}
          </p>
        </div>
      )}
    </HomeCard>
  );
}
