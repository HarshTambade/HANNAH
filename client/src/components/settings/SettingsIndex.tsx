import { useState } from "react";
import { ArrowUpRight, Search, Sparkles } from "lucide-react";
import { filterSettings, resolveSettings, type ResolvedSettingsEntry, type SettingsEnvironment, type SettingsTarget } from "../../services/settingsMap";
import { hrefFor, onTargetClick } from "./navigation";

function TargetLink({ target, primary }: { target: SettingsTarget; primary?: boolean }) {
  const label = target.kind === "ask" ? `${target.label}: “${target.prompt}”` : target.label;
  return (
    <a
      href={hrefFor(target)}
      onClick={(event) => onTargetClick(event, target)}
      className={`inline-flex max-w-full items-center gap-1 rounded-lg border px-2 py-1 text-xs font-medium ${primary ? "border-brand-200 bg-brand-50 text-brand-800 hover:bg-brand-100" : "border-slate-200 bg-white text-slate-700 hover:bg-slate-50"}`}
      data-target-kind={target.kind}
    >
      {target.kind === "ask" ? <Sparkles size={12} aria-hidden="true" /> : <ArrowUpRight size={12} aria-hidden="true" />}
      <span className="truncate">{label}</span>
    </a>
  );
}

function Row({ entry }: { entry: ResolvedSettingsEntry }) {
  return (
    <li className={`py-2.5 ${entry.available ? "" : "opacity-70"}`} data-settings-id={entry.id} aria-disabled={entry.available ? undefined : true}>
      <p className="text-sm font-medium text-ink">{entry.title}</p>
      <p className="text-xs leading-5 text-slate-500">{entry.description}</p>
      {entry.available ? (
        <div className="mt-1.5 flex flex-wrap gap-1.5">
          <TargetLink target={entry.target} primary />
          {entry.also.map((target) => <TargetLink key={`${target.kind}-${target.label}`} target={target} />)}
        </div>
      ) : (
        <p className="mt-1 text-xs text-slate-600"><span className="font-semibold">Unavailable:</span> {entry.unavailable}</p>
      )}
    </li>
  );
}

/** Settings → All settings: the 22 sections, searchable, each linking where it's really changed. */
export default function SettingsIndex({ env }: { env: SettingsEnvironment }) {
  const [query, setQuery] = useState("");
  const entries = resolveSettings(env);
  const shown = filterSettings(entries, query);
  const onOS = env.hannahOS === "up";
  return (
    <div>
      <label className="flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-1.5">
        <Search size={14} className="text-slate-400" aria-hidden="true" />
        <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search settings" aria-label="Search settings" className="min-w-0 flex-1 bg-transparent text-sm text-ink outline-none" />
      </label>
      {onOS && <p className="mt-2 text-xs text-slate-500">“Ask HANNAH OS” opens This computer with the request filled in. HANNAH OS shows a plan with each step's risk; nothing changes until you approve it.</p>}
      {shown.length === 0 ? (
        <p className="mt-3 text-sm text-slate-500">No setting matches “{query}”.</p>
      ) : (
        <ul className="mt-2 divide-y divide-slate-100" aria-label="All settings">
          {shown.map((entry) => <Row key={entry.id} entry={entry} />)}
        </ul>
      )}
    </div>
  );
}
