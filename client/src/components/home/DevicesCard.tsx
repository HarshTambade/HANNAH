import { Cpu } from "lucide-react";
import type { CardResult, DevicesSnapshot } from "../../services/desktopHome";
import { HomeCard, StatusDot } from "./HomeCard";

const KIND: Record<string, string> = { robot: "Robot", hub: "Hub", device: "Device" };

export function DevicesCard({ result, busy, onRefresh, onOpen }: { result: CardResult<DevicesSnapshot> | null; busy: boolean; onRefresh: () => void; onOpen: () => void }) {
  return (
    <HomeCard id="devices" title="Devices" icon={<Cpu size={16} aria-hidden="true" />} result={result} busy={busy} onRefresh={onRefresh}
      action={<button type="button" onClick={onOpen} className="btn-ghost text-xs">Open</button>}>
      {(data) => (
        <>
          <p className="text-xs text-slate-600"><span className="font-semibold tabular-nums text-ink">{data.counts.online}</span> of {data.counts.total} online</p>
          <ul className="mt-2 space-y-1.5">
            {data.items.map((item) => (
              <li key={item.id} className="flex items-center gap-2 rounded-xl bg-slate-50 px-3 py-2 text-sm">
                <StatusDot tone={item.connection === "online" ? "green" : item.connection === "error" ? "red" : "slate"} />
                <span className="min-w-0 flex-1 truncate text-ink" title={item.name}>{item.name}</span>
                <span className="shrink-0 text-xs text-slate-600">{KIND[item.kind] ?? item.kind} · {item.connection}{item.simulated ? " · simulated" : ""}</span>
              </li>
            ))}
          </ul>
        </>
      )}
    </HomeCard>
  );
}
