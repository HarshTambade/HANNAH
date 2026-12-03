/**
 * The Apps tab of "This computer": HANNAH OS's application manager.
 *
 * Everything here goes through the per-user Intelligence Service
 * (services/HannahOS.ts):
 * - the installed apps and the ones that can be opened come from apps.list;
 * - search covers the apt archive, the Snap Store and Flathub (apps.search);
 * - Details shows one package before anything is done with it: version, where
 *   it comes from and whether that source is verified, size, licence and, for a
 *   Flatpak, its sandbox permissions (apps.info);
 * - Open, Install, Remove and Update never run straight away: each makes a plan
 *   (apps.plan) shown in the same PlanView as the Ask tab, with the package's
 *   source and permissions on the step, and runs only when you approve it.
 *   Installing from an unverified source (a PPA, a Flatpak remote that isn't
 *   Flathub) is refused by HANNAH OS before you are asked.
 *
 * Nothing is invented when the service can't say: unknown values read
 * "unknown", missing package tools are listed as unavailable.
 */
import { useCallback, useId, useMemo, useState, type FormEvent } from "react";
import { AppWindow, Download, ExternalLink, Info, LoaderCircle, Play, RefreshCw, Search, Sparkles, Trash2 } from "lucide-react";
import {
  formatValue, HannahOS, type AppCatalog, type AppPlanRequest, type AppSearchResult, type PackageInfo, type Plan, webAddress,
} from "../../services/HannahOS";
import {
  button, card, errorText, input, LoadError, Loading, Notice, PackageDetails, PlanView, primary, useLoad, type AskPhase,
} from "../SystemPage";

type PackageRef = { source: "apt" | "snap" | "flatpak"; id: string; name?: string };

const SOURCE_NAME: Record<string, string> = { apt: "Debian packages (apt)", snap: "Snaps", flatpak: "Flatpaks (Flathub)" };
const SOURCE_SHORT: Record<string, string> = { apt: "apt", deb: "apt", snap: "snap", flatpak: "flatpak", local: "local", unknown: "unknown" };
const MAX_SHOWN = 200;
/** A source group this small starts open, so installed apps without a desktop entry are visible without filtering. */
const SMALL_GROUP = 30;

const sizeText = (bytes: number | null) => (bytes === null ? "unknown" : formatValue("sizeBytes", bytes));
const describeRequest = (request: AppPlanRequest) =>
  request.op === "launch" ? `open ${request.desktop_id}` : request.op === "update" ? `update ${request.source ?? "all"} apps` : `${request.op} ${request.id}`;

function usePlanFlow(onFinished: () => void) {
  const [phase, setPhase] = useState<AskPhase>("idle");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [error, setError] = useState("");
  const [asked, setAsked] = useState("");

  const propose = async (request: AppPlanRequest) => {
    if (phase === "asking" || phase === "approving") return;
    setError("");
    setPlan(null);
    setAsked(describeRequest(request));
    setPhase("asking");
    try {
      const next = await HannahOS.planApp(request);
      setPlan(next);
      setPhase(["done", "failed", "cancelled"].includes(next.status) ? "finished" : "planned");
    } catch (reason) {
      setError(errorText(reason));
      setPhase("idle");
    }
  };
  const approve = async () => {
    if (!plan) return;
    setError("");
    setPhase("approving");
    try {
      setPlan(await HannahOS.approve(plan));
      setPhase("finished");
      onFinished();
    } catch (reason) {
      setError(errorText(reason));
      setPhase("planned");
    }
  };
  const cancel = async () => {
    if (!plan) return;
    setPhase("cancelled");
    try {
      await HannahOS.cancel(plan);
    } catch {
      // A plan that wasn't approved never runs; the service drops it on its own.
    }
  };
  const busy = phase === "asking" || phase === "approving";
  return { phase, plan, error, asked, busy, propose, approve, cancel };
}

function SourceBadge({ source }: { source: string }) {
  return <span className="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 font-mono text-[11px] text-slate-700">{SOURCE_SHORT[source] ?? source}</span>;
}

function InfoPanel({ target, busy, onPlan, onClose }: { target: PackageRef; busy: boolean; onPlan: (request: AppPlanRequest) => void; onClose: () => void }) {
  const load = useCallback(() => HannahOS.appInfo(target.source, target.id), [target.source, target.id]);
  const { data, error, loading, reload } = useLoad<PackageInfo>(load);
  return (
    <section className={card} aria-labelledby="app-info-heading" data-testid="app-info">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 id="app-info-heading" className="text-base font-semibold text-slate-900">{data?.name || target.name || target.id}</h3>
          <p className="mt-0.5 flex flex-wrap items-center gap-1.5 text-xs text-slate-500"><SourceBadge source={target.source} /><span className="break-all font-mono">{target.id}</span></p>
        </div>
        <button type="button" className={button} onClick={onClose}>Close</button>
      </div>
      {error ? <div className="mt-3"><LoadError text={error} onRetry={() => void reload()} /></div> : !data || loading ? <div className="mt-3"><Loading what={`${target.id}'s details`} /></div> : (
        <div className="mt-3 space-y-3">
          {data.summary && <p className="text-sm text-slate-700">{data.summary}</p>}
          <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm">
            <dt className="text-slate-500">Installed</dt><dd className="text-slate-900">{data.installed === null ? "unknown" : data.installed ? `yes${data.installedVersion ? ` (${data.installedVersion})` : ""}` : "no"}</dd>
            <dt className="text-slate-500">Version</dt><dd className="text-slate-900">{data.version ?? "unknown"}</dd>
            <dt className="text-slate-500">Size</dt><dd className="text-slate-900">{data.installedSizeBytes !== null ? `${sizeText(data.installedSizeBytes)} installed` : "unknown"}{data.downloadSizeBytes !== null ? ` · ${sizeText(data.downloadSizeBytes)} download` : ""}</dd>
            <dt className="text-slate-500">Licence</dt><dd className="text-slate-900">{data.license ?? "unknown"}</dd>
            {data.homepage && <><dt className="text-slate-500">Homepage</dt><dd className="min-w-0 break-all">{webAddress(data.homepage) ? <a className="inline-flex items-center gap-1 text-sky-800 underline" href={webAddress(data.homepage) as string} target="_blank" rel="noreferrer noopener">{data.homepage}<ExternalLink className="h-3 w-3" aria-hidden="true" /></a> : <span className="font-mono text-xs">{data.homepage}</span>}</dd></>}
          </dl>
          <PackageDetails pkg={data} />
          {Object.keys(data.errors).length > 0 && (
            <Notice tone="amber"><p className="font-medium">Some details couldn't be read</p><ul className="mt-1 list-disc pl-5">{Object.entries(data.errors).map(([key, text]) => <li key={key}>{text}</li>)}</ul></Notice>
          )}
          <div className="flex flex-wrap gap-2">
            {data.desktopEntries.map((entry) => (
              <button key={entry.id} type="button" className={primary} disabled={busy} onClick={() => onPlan({ op: "launch", desktop_id: entry.id })}>
                <Play className="h-4 w-4" aria-hidden="true" />Open {entry.name}
              </button>
            ))}
            {data.installed === false && (
              <button type="button" className={primary} disabled={busy || data.verified === false} onClick={() => onPlan({ op: "install", source: target.source, id: target.id })} data-testid="app-install">
                <Download className="h-4 w-4" aria-hidden="true" />Install…
              </button>
            )}
            {data.installed === true && (
              <button type="button" className={button} disabled={busy} onClick={() => onPlan({ op: "remove", source: target.source, id: target.id })} data-testid="app-remove">
                <Trash2 className="h-4 w-4" aria-hidden="true" />Remove…
              </button>
            )}
          </div>
          {data.installed === false && data.verified === false && <p className="text-xs text-rose-800">HANNAH OS won't install from a source it can't verify.</p>}
          <p className="text-xs text-slate-500">Install and Remove show a plan first; nothing changes until you approve it, and the system asks for your administrator password.</p>
        </div>
      )}
    </section>
  );
}

function SearchPanel({ busy, onDetails, onPlan }: { busy: boolean; onDetails: (ref: PackageRef) => void; onPlan: (request: AppPlanRequest) => void }) {
  const [query, setQuery] = useState("");
  const [source, setSource] = useState<"" | "apt" | "snap" | "flatpak">("");
  const [state, setState] = useState<{ loading: boolean; results?: AppSearchResult[]; unavailable?: Record<string, string>; error?: string }>({ loading: false });
  const queryId = useId();
  const sourceId = useId();
  const valid = /^[A-Za-z0-9][A-Za-z0-9 ._+-]{0,63}$/.test(query.trim());
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!valid || state.loading) return;
    setState({ loading: true });
    try {
      const found = await HannahOS.searchApps(query.trim(), source || undefined);
      setState({ loading: false, ...found });
    } catch (reason) {
      setState({ loading: false, error: errorText(reason) });
    }
  };
  return (
    <section className={card} aria-labelledby="app-search-heading">
      <h3 id="app-search-heading" className="flex items-center gap-2 text-base font-semibold text-slate-900"><Search className="h-4 w-4 text-slate-500" aria-hidden="true" />Find an app</h3>
      <form className="mt-3 flex flex-col gap-2 sm:flex-row" onSubmit={(event) => void submit(event)} role="search">
        <label htmlFor={queryId} className="sr-only">App name</label>
        <input id={queryId} className={input} value={query} maxLength={64} onChange={(event) => setQuery(event.target.value)} placeholder="For example: video editor" data-testid="app-search" />
        <label htmlFor={sourceId} className="sr-only">Where to search</label>
        <select id={sourceId} className={`${input} sm:w-48`} value={source} onChange={(event) => setSource(event.target.value as typeof source)}>
          <option value="">Every source</option>
          <option value="flatpak">Flathub</option>
          <option value="apt">apt (Ubuntu archive)</option>
          <option value="snap">Snap Store</option>
        </select>
        <button type="submit" className={primary} disabled={!valid || state.loading}>{state.loading ? <LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" /> : <Search className="h-4 w-4" aria-hidden="true" />}Search</button>
      </form>
      {query.trim() && !valid && <p className="mt-2 text-xs text-amber-900">Use letters, digits, spaces and . _ + - only (up to 64).</p>}
      {state.error && <div className="mt-3" role="alert"><Notice tone="rose">{state.error}</Notice></div>}
      {state.unavailable && Object.keys(state.unavailable).length > 0 && (
        <p className="mt-2 text-xs text-slate-600">Not searched: {Object.entries(state.unavailable).map(([key, why]) => `${SOURCE_SHORT[key] ?? key} (${why})`).join("; ")}</p>
      )}
      {state.results && (state.results.length ? (
        <ul className="mt-3 divide-y divide-slate-100" data-testid="app-search-results">
          {state.results.map((result) => (
            <li key={`${result.source}-${result.id}`} className="flex flex-wrap items-start justify-between gap-2 py-2">
              <div className="min-w-0">
                <p className="flex flex-wrap items-center gap-1.5 text-sm font-medium text-slate-900">{result.name}<SourceBadge source={result.source} /></p>
                <p className="break-all font-mono text-xs text-slate-500">{[result.id, result.version, result.publisher && `by ${result.publisher}`].filter(Boolean).join(" · ")}</p>
                {result.summary && <p className="text-sm text-slate-600">{result.summary}</p>}
              </div>
              <div className="flex gap-2">
                <button type="button" className={button} onClick={() => onDetails({ source: result.source, id: result.id, name: result.name })}><Info className="h-4 w-4" aria-hidden="true" />Details</button>
                <button type="button" className={button} disabled={busy} onClick={() => onPlan({ op: "install", source: result.source, id: result.id })}><Download className="h-4 w-4" aria-hidden="true" />Install…</button>
              </div>
            </li>
          ))}
        </ul>
      ) : <p className="mt-3 text-sm text-slate-500">Nothing matched.</p>)}
    </section>
  );
}

function InstalledPanel({ catalog, busy, onDetails, onPlan, onReload, loading }: {
  catalog: AppCatalog; busy: boolean; loading: boolean; onDetails: (ref: PackageRef) => void; onPlan: (request: AppPlanRequest) => void; onReload: () => void;
}) {
  const [filter, setFilter] = useState("");
  const [updateSource, setUpdateSource] = useState<"" | "apt" | "snap" | "flatpak">("");
  const filterId = useId();
  const updateId = useId();
  const needle = filter.trim().toLowerCase();
  const launchable = useMemo(() => catalog.launchable.filter((app) => !needle || `${app.name} ${app.desktopId} ${app.packageId ?? ""}`.toLowerCase().includes(needle)), [catalog.launchable, needle]);
  const bySource = useMemo(() => (["flatpak", "snap", "apt"] as const).map((source) => [source, catalog.installed.filter((app) => app.source === source && (!needle || `${app.name} ${app.id}`.toLowerCase().includes(needle)))] as const), [catalog.installed, needle]);
  return (
    <div className="space-y-4">
      <section className={card} aria-labelledby="app-installed-heading">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="app-installed-heading" className="flex items-center gap-2 text-base font-semibold text-slate-900"><AppWindow className="h-4 w-4 text-slate-500" aria-hidden="true" />Your apps</h3>
          <button type="button" className={button} onClick={onReload} disabled={loading}><RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} aria-hidden="true" />{loading ? "Reading…" : "Read again"}</button>
        </div>
        <label htmlFor={filterId} className="sr-only">Filter installed apps</label>
        <input id={filterId} className={`${input} mt-3`} value={filter} onChange={(event) => setFilter(event.target.value)} placeholder="Filter installed apps" />
        {Object.keys(catalog.unavailable).length > 0 && (
          <p className="mt-2 text-xs text-slate-600">Unavailable here: {Object.entries(catalog.unavailable).map(([key, why]) => `${SOURCE_SHORT[key] ?? key} (${why})`).join("; ")}</p>
        )}
        <h4 className="mt-4 text-sm font-semibold text-slate-800">Apps you can open ({launchable.length})</h4>
        {launchable.length ? (
          <ul className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2" data-testid="app-launchable">
            {launchable.slice(0, MAX_SHOWN).map((app) => {
              const source = SOURCE_SHORT[app.source] ?? app.source;
              const known = app.packageId && (source === "apt" || source === "snap" || source === "flatpak");
              return (
                <li key={app.desktopId} className="flex items-center justify-between gap-2 rounded-xl border border-slate-200 p-2.5">
                  <div className="min-w-0">
                    <p className="truncate text-sm font-medium text-slate-900">{app.name}</p>
                    <p className="flex items-center gap-1.5 truncate text-xs text-slate-500"><SourceBadge source={app.source} /><span className="truncate font-mono">{app.packageId ?? app.desktopId}</span></p>
                  </div>
                  <div className="flex shrink-0 gap-1.5">
                    {known && <button type="button" className={button} aria-label={`Details: ${app.name}`} onClick={() => onDetails({ source: source as PackageRef["source"], id: app.packageId as string, name: app.name })}><Info className="h-4 w-4" aria-hidden="true" /></button>}
                    <button type="button" className={button} disabled={busy} onClick={() => onPlan({ op: "launch", desktop_id: app.desktopId })} aria-label={`Open ${app.name}`}><Play className="h-4 w-4" aria-hidden="true" />Open…</button>
                  </div>
                </li>
              );
            })}
          </ul>
        ) : <p className="mt-2 text-sm text-slate-500">{needle ? "No app you can open matches." : "HANNAH OS found no desktop entries."}</p>}
        {launchable.length > MAX_SHOWN && <p className="mt-1 text-xs text-slate-500">and {launchable.length - MAX_SHOWN} more; filter to find them.</p>}
        <div className="mt-4 space-y-2">
          {bySource.map(([source, items]) => (
            <details key={source} className="rounded-xl border border-slate-200 p-3" open={items.length > 0 && items.length <= SMALL_GROUP}>
              <summary className="cursor-pointer text-sm font-semibold text-slate-900">{SOURCE_NAME[source]} <span className="font-normal text-slate-500">({items.length})</span></summary>
              <ul className="mt-2 divide-y divide-slate-100">
                {items.slice(0, MAX_SHOWN).map((app) => (
                  <li key={`${source}-${app.id}`} className="flex items-center justify-between gap-2 py-1.5 text-sm">
                    <span className="min-w-0"><span className="block truncate text-slate-900">{app.name}</span><span className="block truncate font-mono text-xs text-slate-500">{[app.id, app.version].filter(Boolean).join(" · ")}</span></span>
                    <span className="flex shrink-0 gap-1.5">
                      <button type="button" className={button} onClick={() => onDetails({ source, id: app.id, name: app.name })}><Info className="h-4 w-4" aria-hidden="true" />Details</button>
                      <button type="button" className={button} disabled={busy} onClick={() => onPlan({ op: "remove", source, id: app.id })} aria-label={`Remove ${app.name}`}><Trash2 className="h-4 w-4" aria-hidden="true" />Remove…</button>
                    </span>
                  </li>
                ))}
              </ul>
              {items.length > MAX_SHOWN && <p className="mt-1 text-xs text-slate-500">and {items.length - MAX_SHOWN} more; filter to find them.</p>}
            </details>
          ))}
        </div>
      </section>
      <section className={card} aria-labelledby="app-update-heading">
        <h3 id="app-update-heading" className="text-base font-semibold text-slate-900">Updates</h3>
        <p className="mt-1 text-sm text-slate-600">Upgrades deb packages (keeping your changed settings), refreshes snaps and updates Flatpaks. You see the plan first.</p>
        <div className="mt-3 flex flex-col gap-2 sm:flex-row">
          <label htmlFor={updateId} className="sr-only">Which apps to update</label>
          <select id={updateId} className={`${input} sm:w-56`} value={updateSource} onChange={(event) => setUpdateSource(event.target.value as typeof updateSource)}>
            <option value="">Every source</option>
            <option value="apt">Debian packages (apt)</option>
            <option value="snap">Snaps</option>
            <option value="flatpak">Flatpaks</option>
          </select>
          <button type="button" className={primary} disabled={busy} onClick={() => onPlan(updateSource ? { op: "update", source: updateSource } : { op: "update" })}><RefreshCw className="h-4 w-4" aria-hidden="true" />Update…</button>
        </div>
      </section>
      <section className={card} aria-labelledby="system-skills">
        <h3 id="system-skills" className="flex items-center gap-2 text-base font-semibold text-slate-900"><Sparkles className="h-4 w-4 text-slate-500" aria-hidden="true" />HANNAH skills</h3>
        {catalog.skills.length ? (
          <ul className="mt-2 space-y-1.5 text-sm">{catalog.skills.map((skill, index) => <li key={`${String(skill.id ?? skill.name)}-${index}`}><span className="font-medium text-slate-900">{String(skill.name ?? skill.id)}</span>{skill.description ? <span className="text-slate-600"> — {String(skill.description)}</span> : null}</li>)}</ul>
        ) : <p className="mt-2 text-sm text-slate-500">No HANNAH skills are installed on this computer.</p>}
      </section>
    </div>
  );
}

export default function AppManager({ onOpenRobots }: { onOpenRobots?: () => void }) {
  const { data, error, loading, reload } = useLoad<AppCatalog>(HannahOS.appCatalog);
  const flow = usePlanFlow(() => void reload());
  const [details, setDetails] = useState<PackageRef | null>(null);
  const plan = (request: AppPlanRequest) => void flow.propose(request);
  return (
    <div className="space-y-4">
      {flow.error && <div role="alert"><Notice tone="rose">{flow.error}</Notice></div>}
      {flow.phase === "asking" && <Loading what={`a plan to ${flow.asked}`} />}
      {flow.plan && <PlanView plan={flow.plan} phase={flow.phase} onApprove={() => void flow.approve()} onCancel={() => void flow.cancel()} onOpenRobots={onOpenRobots} />}
      {details && <InfoPanel key={`${details.source}-${details.id}`} target={details} busy={flow.busy} onPlan={plan} onClose={() => setDetails(null)} />}
      <SearchPanel busy={flow.busy} onDetails={setDetails} onPlan={plan} />
      {error ? <LoadError text={error} onRetry={() => void reload()} /> : !data ? <Loading what="the installed apps" /> : (
        <InstalledPanel catalog={data} busy={flow.busy} loading={loading} onDetails={setDetails} onPlan={plan} onReload={() => void reload()} />
      )}
    </div>
  );
}
