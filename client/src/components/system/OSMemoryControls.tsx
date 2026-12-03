/**
 * HANNAH OS memory controls: every category with its count, an on/off switch
 * and how long it is kept; the memories themselves to view, search, correct
 * and forget; export; and where memory is stored and synced.
 *
 * It talks only through the injected `call(method, params)` (the Intelligence
 * Service's methods, reached through services/HannahOS.ts). A method the
 * service doesn't answer yet (memory.kinds, memory.set_kind_enabled,
 * memory.update, memory.set_retention on an older service) makes that
 * control say "unavailable" rather than pretend. No sample data: before the
 * first answer it says it is loading, and on failure it says what failed.
 *
 * Search and the kind filter work in the browser over the memories loaded
 * (the newest 500 in the workspace); the service's memory.list doesn't take a
 * search term over RPC yet, so older memories beyond those aren't searched.
 */
import { useCallback, useEffect, useId, useMemo, useState, type FormEvent } from "react";
import { Download, LoaderCircle, Pencil, RefreshCw, Search, Trash2 } from "lucide-react";

export type MemoryCall = (method: string, params?: Record<string, unknown>) => Promise<unknown>;

export interface OSMemoryControlsProps {
  call: MemoryCall;
  /** The workspace (project scope) shown first. */
  initialWorkspace?: string;
}

export interface MemoryKind {
  kind: string;
  label: string;
  count: number;
  enabled: boolean;
  retentionDays: number | null;
  retentionSource: string;
}

export interface MemoryItem {
  id: number;
  kind: string;
  workspace: string;
  text: string;
  source: string;
  created: number;
  updated: number;
}

interface StorageStatus {
  storage: string;
  server: string | null;
  exportPath: string | null;
  autoSync: boolean;
  problem: string | null;
  last: { at: number; ok: boolean; error?: string } | null;
}

const card = "rounded-2xl border border-slate-200/80 bg-white p-4 shadow-[0_1px_2px_rgba(15,23,42,0.04)] sm:p-5";
const button = "inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-300 bg-white px-3 py-1.5 text-sm font-medium text-slate-800 hover:bg-slate-50 disabled:opacity-50";
const primary = "inline-flex items-center justify-center gap-1.5 rounded-lg bg-slate-900 px-3 py-1.5 text-sm font-medium text-white hover:bg-slate-800 disabled:opacity-50";
const input = "w-full rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm text-slate-900";

const RETENTION_CHOICES: Array<{ value: string; label: string }> = [
  { value: "forever", label: "Until forgotten" },
  { value: "7", label: "7 days" },
  { value: "30", label: "30 days" },
  { value: "90", label: "90 days" },
  { value: "365", label: "1 year" },
];
const WORKSPACE = /^[A-Za-z0-9._-]{1,64}$/;

const asRecord = (value: unknown): Record<string, unknown> => (value && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : {});
const asNumber = (value: unknown, fallback = 0) => (typeof value === "number" && Number.isFinite(value) ? value : fallback);
const asString = (value: unknown, fallback = "") => (typeof value === "string" ? value : fallback);

function errorCode(reason: unknown): string {
  return asString(asRecord(reason).code);
}

/** True when the service doesn't have the method (yet), as opposed to refusing this call. */
export function isUnavailable(reason: unknown): boolean {
  const code = errorCode(reason);
  return code === "unknown-method" || code === "not-connected" || code === "unavailable";
}

function errorText(reason: unknown): string {
  if (reason instanceof Error) return reason.message;
  const message = asRecord(reason).message;
  return typeof message === "string" ? message : "Something went wrong.";
}

export function normalizeKinds(value: unknown): MemoryKind[] {
  const list = Array.isArray(value) ? value : asRecord(value).kinds;
  if (!Array.isArray(list)) return [];
  return list.map(asRecord).filter((item) => typeof item.kind === "string").map((item) => ({
    kind: item.kind as string,
    label: asString(item.label, item.kind as string),
    count: asNumber(item.count),
    enabled: item.enabled !== false,
    retentionDays: typeof item.retentionDays === "number" ? item.retentionDays : null,
    retentionSource: asString(item.retentionSource, "default"),
  }));
}

export function normalizeMemories(value: unknown): MemoryItem[] {
  const list = Array.isArray(value) ? value : asRecord(value).memories;
  if (!Array.isArray(list)) return [];
  return list.map(asRecord).filter((item) => typeof item.id === "number" && typeof item.text === "string").map((item) => {
    const created = asNumber(item.created);
    return {
      id: item.id as number,
      kind: asString(item.kind),
      workspace: asString(item.workspace, "default"),
      text: item.text as string,
      source: asString(item.source),
      created,
      updated: asNumber(item.updated, created),
    };
  });
}

function normalizeStorage(value: unknown): StorageStatus | null {
  const raw = asRecord(asRecord(value).memoryStorage ?? value);
  if (typeof raw.storage !== "string") return null;
  const last = asRecord(raw.last);
  return {
    storage: raw.storage,
    server: typeof raw.server === "string" ? raw.server : null,
    exportPath: typeof raw.exportPath === "string" ? raw.exportPath : null,
    autoSync: raw.autoSync !== false,
    problem: typeof raw.problem === "string" ? raw.problem : null,
    last: typeof last.at === "number" ? { at: last.at, ok: last.ok === true, error: typeof last.error === "string" ? last.error : undefined } : null,
  };
}

const when = (epoch: number) => (epoch ? new Date(epoch * 1000).toLocaleString() : "unknown");
const retentionValue = (days: number | null) => (days === null ? "forever" : String(days));

const STORAGE_TEXT: Record<string, string> = {
  local: "On this computer only. Nothing is copied or sent anywhere.",
  private: "On this computer, plus a copy in a folder you chose. Never sent over the network.",
  cloud: "On this computer, plus an end-to-end encrypted copy on your HANNAH server.",
  hybrid: "On this computer; preferences, projects, tasks, knowledge, apps, workflows and agent memories without data about this computer are also kept, end-to-end encrypted, on your HANNAH server.",
};

export default function OSMemoryControls({ call, initialWorkspace = "default" }: OSMemoryControlsProps) {
  const [workspace, setWorkspace] = useState(initialWorkspace);
  const [workspaceDraft, setWorkspaceDraft] = useState(initialWorkspace);
  const [kinds, setKinds] = useState<MemoryKind[] | undefined>(undefined);
  const [kindsError, setKindsError] = useState("");
  const [kindsUnavailable, setKindsUnavailable] = useState(false);
  const [memories, setMemories] = useState<MemoryItem[] | undefined>(undefined);
  const [memoriesError, setMemoriesError] = useState("");
  const [storage, setStorage] = useState<StorageStatus | null | undefined>(undefined);
  const [unavailable, setUnavailable] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState("");
  const [problem, setProblem] = useState("");
  const [notice, setNotice] = useState("");
  const [search, setSearch] = useState("");
  const [kindFilter, setKindFilter] = useState("");
  const [editing, setEditing] = useState<{ id: number; text: string } | null>(null);
  const ids = { workspace: useId(), search: useId(), kind: useId(), edit: useId() };

  const loadKinds = useCallback(async () => {
    setKindsError("");
    try {
      setKinds(normalizeKinds(await call("memory.kinds", { workspace })));
      setKindsUnavailable(false);
    } catch (reason) {
      if (isUnavailable(reason)) { setKindsUnavailable(true); setKinds([]); } else setKindsError(errorText(reason));
    }
  }, [call, workspace]);

  const loadMemories = useCallback(async () => {
    setMemoriesError("");
    try {
      setMemories(normalizeMemories(await call("memory.list", { workspace, limit: 500 })));
    } catch (reason) {
      setMemoriesError(errorText(reason));
    }
  }, [call, workspace]);

  const loadStorage = useCallback(async () => {
    try {
      setStorage(normalizeStorage(await call("intelligence.hello")));
    } catch {
      setStorage(null);
    }
  }, [call]);

  useEffect(() => { void loadKinds(); void loadMemories(); }, [loadKinds, loadMemories]);
  useEffect(() => { void loadStorage(); }, [loadStorage]);

  const run = async (key: string, method: string, work: () => Promise<void>) => {
    setBusy(key); setProblem(""); setNotice("");
    try {
      await work();
    } catch (reason) {
      if (isUnavailable(reason)) setUnavailable((current) => ({ ...current, [method]: true }));
      setProblem(isUnavailable(reason) ? `This HANNAH OS service doesn't offer that yet (${method}).` : errorText(reason));
    } finally {
      setBusy("");
    }
  };

  const toggleKind = (item: MemoryKind) => run(`kind:${item.kind}`, "memory.set_kind_enabled", async () => {
    await call("memory.set_kind_enabled", { kind: item.kind, enabled: !item.enabled });
    await loadKinds();
  });

  const changeRetention = (item: MemoryKind, choice: string) => run(`retention:${item.kind}`, "memory.set_retention", async () => {
    await call("memory.set_retention", { kind: item.kind, days: choice === "forever" ? null : Number(choice) });
    await loadKinds();
  });

  const saveEdit = (event: FormEvent) => {
    event.preventDefault();
    if (!editing || !editing.text.trim()) return;
    void run(`edit:${editing.id}`, "memory.update", async () => {
      await call("memory.update", { id: editing.id, text: editing.text.trim() });
      setEditing(null);
      setNotice("Corrected.");
      await loadMemories();
    });
  };

  const forget = (item: MemoryItem) => {
    if (typeof window !== "undefined" && !window.confirm(`Forget this for good?\n\n${item.text.slice(0, 200)}`)) return;
    void run(`forget:${item.id}`, "memory.forget", async () => {
      await call("memory.forget", { id: item.id });
      await Promise.all([loadMemories(), loadKinds()]);
    });
  };

  const exportAll = () => run("export", "memory.export", async () => {
    const everything = await call("memory.export");
    const url = URL.createObjectURL(new Blob([JSON.stringify(everything, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `hannah-os-memory-${new Date().toISOString().slice(0, 10)}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });

  const syncNow = () => run("sync", "memory.sync", async () => {
    const result = asRecord(await call("memory.sync"));
    setStorage(normalizeStorage(result.status) ?? storage ?? null);
    setNotice(result.synced === true ? "Synced." : asString(result.reason) || (asString(result.exported) ? `Copied to ${asString(result.exported)}.` : "Done."));
    await Promise.all([loadMemories(), loadKinds()]);
  });

  const changeWorkspace = (event: FormEvent) => {
    event.preventDefault();
    const next = workspaceDraft.trim();
    if (!WORKSPACE.test(next)) { setProblem("A workspace is 1-64 letters, digits, dots, dashes or underscores."); return; }
    setProblem("");
    setMemories(undefined);
    setWorkspace(next);
  };

  const shown = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (memories ?? []).filter((item) => (!kindFilter || item.kind === kindFilter) && (!needle || item.text.toLowerCase().includes(needle)));
  }, [memories, search, kindFilter]);
  const labelOf = (kind: string) => kinds?.find((item) => item.kind === kind)?.label ?? kind;

  return (
    <div className="space-y-4">
      <section className={card} aria-labelledby="os-memory-kinds">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="os-memory-kinds" className="text-base font-semibold text-slate-900">What HANNAH OS may remember</h3>
          <button type="button" className={button} onClick={() => void exportAll()} disabled={busy === "export"}>
            <Download className="h-4 w-4" aria-hidden="true" />Export everything
          </button>
        </div>
        <p className="mt-1 text-sm text-slate-600">
          Turning a category off stops HANNAH storing or using it; what is already stored stays here until you forget it. Passwords, keys and tokens are never kept in memory.
        </p>
        <form className="mt-3 flex flex-col gap-2 sm:flex-row sm:items-end" onSubmit={changeWorkspace}>
          <div className="grow">
            <label htmlFor={ids.workspace} className="text-xs font-medium text-slate-600">Workspace (project scope)</label>
            <input id={ids.workspace} className={input} value={workspaceDraft} maxLength={64} onChange={(event) => setWorkspaceDraft(event.target.value)} />
          </div>
          <button type="submit" className={button} disabled={workspaceDraft.trim() === workspace}>Show</button>
        </form>
        <div className="mt-3">
          {kindsUnavailable ? (
            <p className="text-sm text-slate-500" data-testid="kinds-unavailable">Category controls are unavailable: this HANNAH OS service doesn't offer memory.kinds yet.</p>
          ) : kindsError ? (
            <p className="text-sm text-rose-700" role="alert">{kindsError} <button type="button" className="underline" onClick={() => void loadKinds()}>Try again</button></p>
          ) : kinds === undefined ? (
            <p className="flex items-center gap-2 text-sm text-slate-500"><LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" />Loading categories…</p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {kinds.map((item) => (
                <li key={item.kind} className="flex flex-col gap-2 py-2 sm:flex-row sm:items-center sm:justify-between" data-testid="memory-kind">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-slate-900">{item.label} <span className="font-normal text-slate-500">({item.count})</span></p>
                    {!item.enabled && <p className="text-xs text-amber-700">Off: nothing new is stored or used.</p>}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <label className="text-xs text-slate-600" htmlFor={`retention-${item.kind}`}>Keep</label>
                    <select
                      id={`retention-${item.kind}`}
                      className="rounded-lg border border-slate-300 bg-white px-2 py-1 text-sm"
                      value={retentionValue(item.retentionDays)}
                      disabled={busy === `retention:${item.kind}` || unavailable["memory.set_retention"]}
                      title={unavailable["memory.set_retention"] ? "Unavailable on this HANNAH OS service" : undefined}
                      onChange={(event) => void changeRetention(item, event.target.value)}
                    >
                      {RETENTION_CHOICES.some((choice) => choice.value === retentionValue(item.retentionDays)) ? null : (
                        <option value={retentionValue(item.retentionDays)}>{item.retentionDays} days</option>
                      )}
                      {RETENTION_CHOICES.map((choice) => <option key={choice.value} value={choice.value}>{choice.label}</option>)}
                    </select>
                    <button
                      type="button"
                      role="switch"
                      aria-checked={item.enabled}
                      aria-label={`${item.label} memories`}
                      className={item.enabled ? primary : button}
                      disabled={busy === `kind:${item.kind}` || unavailable["memory.set_kind_enabled"]}
                      onClick={() => void toggleKind(item)}
                    >
                      {item.enabled ? "On" : "Off"}
                    </button>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>
        {(unavailable["memory.set_kind_enabled"] || unavailable["memory.set_retention"]) && (
          <p className="mt-2 text-xs text-slate-500">Some controls are unavailable on this HANNAH OS service.</p>
        )}
      </section>

      <section className={card} aria-labelledby="os-memory-list">
        <h3 id="os-memory-list" className="text-base font-semibold text-slate-900">Memories in {workspace}</h3>
        <div className="mt-3 flex flex-col gap-2 sm:flex-row">
          <div className="relative grow">
            <label htmlFor={ids.search} className="sr-only">Search memories</label>
            <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-400" aria-hidden="true" />
            <input id={ids.search} className={`${input} pl-8`} value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search loaded memories" />
          </div>
          <label htmlFor={ids.kind} className="sr-only">Category</label>
          <select id={ids.kind} className="rounded-lg border border-slate-300 bg-white px-2 py-2 text-sm" value={kindFilter} onChange={(event) => setKindFilter(event.target.value)}>
            <option value="">All categories</option>
            {Array.from(new Set([...(kinds ?? []).map((item) => item.kind), ...(memories ?? []).map((item) => item.kind)])).map((kind) => (
              <option key={kind} value={kind}>{labelOf(kind)}</option>
            ))}
          </select>
        </div>
        {problem && <p className="mt-3 rounded-lg bg-rose-50 px-3 py-2 text-sm text-rose-800" role="alert">{problem}</p>}
        {notice && <p className="mt-3 rounded-lg bg-emerald-50 px-3 py-2 text-sm text-emerald-800" role="status">{notice}</p>}
        <div className="mt-3">
          {memoriesError ? (
            <p className="text-sm text-rose-700" role="alert">{memoriesError} <button type="button" className="underline" onClick={() => void loadMemories()}>Try again</button></p>
          ) : memories === undefined ? (
            <p className="flex items-center gap-2 text-sm text-slate-500"><LoaderCircle className="h-4 w-4 animate-spin" aria-hidden="true" />Loading memories…</p>
          ) : !shown.length ? (
            <p className="text-sm text-slate-500">{memories.length ? "Nothing matches." : "Nothing is stored in this workspace."}</p>
          ) : (
            <ul className="divide-y divide-slate-100">
              {shown.map((item) => (
                <li key={item.id} className="py-2" data-testid="os-memory">
                  {editing?.id === item.id ? (
                    <form className="flex flex-col gap-2" onSubmit={saveEdit}>
                      <label htmlFor={ids.edit} className="sr-only">Corrected text</label>
                      <textarea id={ids.edit} className={input} rows={3} maxLength={4000} value={editing.text}
                        onChange={(event) => setEditing({ id: item.id, text: event.target.value })} />
                      <div className="flex gap-2">
                        <button type="submit" className={primary} disabled={!editing.text.trim() || busy === `edit:${item.id}`}>Save correction</button>
                        <button type="button" className={button} onClick={() => setEditing(null)}>Cancel</button>
                      </div>
                    </form>
                  ) : (
                    <div className="flex items-start justify-between gap-3">
                      <div className="min-w-0">
                        <p className="break-words text-sm text-slate-900">{item.text}</p>
                        <p className="text-xs text-slate-500">
                          {[labelOf(item.kind), item.source === "sync" ? "from another device" : item.source, `stored ${when(item.created)}`,
                            item.updated !== item.created ? `corrected ${when(item.updated)}` : ""].filter(Boolean).join(" · ")}
                        </p>
                      </div>
                      <div className="flex shrink-0 gap-2">
                        <button type="button" className={button} aria-label={`Correct: ${item.text.slice(0, 80)}`}
                          disabled={unavailable["memory.update"]} title={unavailable["memory.update"] ? "Unavailable on this HANNAH OS service" : undefined}
                          onClick={() => setEditing({ id: item.id, text: item.text })}>
                          <Pencil className="h-4 w-4" aria-hidden="true" />Correct
                        </button>
                        <button type="button" className={button} aria-label={`Forget: ${item.text.slice(0, 80)}`}
                          disabled={busy === `forget:${item.id}`} onClick={() => forget(item)}>
                          <Trash2 className="h-4 w-4" aria-hidden="true" />Forget
                        </button>
                      </div>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      </section>

      <section className={card} aria-labelledby="os-memory-sync">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 id="os-memory-sync" className="text-base font-semibold text-slate-900">Where memory is kept</h3>
          <button type="button" className={button} onClick={() => void syncNow()}
            disabled={busy === "sync" || !storage || storage.storage === "local" || unavailable["memory.sync"]}>
            <RefreshCw className={`h-4 w-4 ${busy === "sync" ? "animate-spin" : ""}`} aria-hidden="true" />Sync now
          </button>
        </div>
        {storage === undefined ? (
          <p className="mt-2 text-sm text-slate-500">Checking…</p>
        ) : storage === null ? (
          <p className="mt-2 text-sm text-slate-500">The storage setting is unavailable from this HANNAH OS service.</p>
        ) : (
          <div className="mt-2 space-y-1 text-sm text-slate-700">
            <p><span className="font-medium capitalize">{storage.storage}</span>: {STORAGE_TEXT[storage.storage] ?? ""}</p>
            {storage.server && <p>Server: {storage.server}{storage.autoSync ? " (synced after each change)" : " (synced when you choose)"}</p>}
            {storage.exportPath && <p>Copy: {storage.exportPath}</p>}
            {storage.last && <p>Last sync: {when(storage.last.at)} — {storage.last.ok ? "ok" : storage.last.error ?? "failed"}</p>}
            {storage.problem && <p className="text-amber-700">{storage.problem}</p>}
            <p className="text-xs text-slate-500">The storage setting is memory.storage in ~/.config/hannah/os.json; it isn't changed from here.</p>
          </div>
        )}
      </section>
    </div>
  );
}
