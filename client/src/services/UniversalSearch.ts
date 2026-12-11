/**
 * Universal search: one query across the app's screens, settings, what's on
 * this device (notes, chats, projects), the signed-in account (server
 * /api/search: projects, tasks, skills, bots, devices, workforce memory,
 * routines, artifacts) and, when wired in, HANNAH OS actions.
 *
 * Every source runs on its own: a source that fails or times out marks its
 * groups "unavailable" and never holds back the others. The account source
 * runs only when signed in to an account; signed out, nothing is sent to the
 * server. The server scopes results to that account (server/search.js).
 *
 * A result only says where to go. Selecting one navigates or opens a screen;
 * a HANNAH action opens the Ask flow prefilled, where the usual approval
 * applies. Search itself never runs anything.
 *
 * Ranking is deterministic: how well the title matches, then the kind's
 * order, then the order the source gave, then id.
 */
import { ROUTE_TITLES, type AppScreen } from "../routes";
import { apiFetch, apiUrl, isAccountSession } from "./api";
import { ChatHistory } from "./ChatHistory";
import { MemoryService } from "./MemoryService";
import { secretIn } from "./MemoryModel";
import { Projects } from "./Projects";

export type SearchKind =
  | "screen" | "setting" | "action" | "project" | "chat" | "note"
  | "task" | "skill" | "bot" | "device" | "memory" | "routine" | "artifact";

/** Group order in the palette. */
export const KIND_ORDER: SearchKind[] = ["screen", "setting", "action", "project", "chat", "note", "task", "skill", "bot", "device", "memory", "routine", "artifact"];

export const KIND_LABELS: Record<SearchKind, string> = {
  screen: "Screens",
  setting: "Settings",
  action: "HANNAH actions",
  project: "Projects",
  chat: "Chats",
  note: "Notes on this device",
  task: "Tasks",
  skill: "Skills",
  bot: "AI teammates",
  device: "Devices",
  memory: "Workforce memory",
  routine: "Routines",
  artifact: "Artifacts",
};

/** Where a result leads. "navigate" opens a screen (optionally at a record or section); "ask" opens the Ask flow with this text, nothing more. */
export type SearchTarget =
  | { type: "navigate"; screen: AppScreen; id?: string; section?: string }
  | { type: "ask"; prompt: string };

export type SearchHit = { kind: SearchKind; id: string; title: string; snippet?: string; keywords?: string[]; target: SearchTarget };
export type SearchResult = SearchHit & { source: string; rank: number };
export type GroupStatus = "ok" | "unavailable";
export type SearchGroup = { kind: SearchKind; label: string; status: GroupStatus; results: SearchResult[] };

export type SearchSource = {
  id: string;
  kinds: SearchKind[];
  search: (query: string, signal: AbortSignal) => Promise<SearchHit[]> | SearchHit[];
};

/** A settings entry the palette can open (the lead passes the settings map). */
export type SettingsEntry = { id: string; title: string; description?: string; keywords?: string[]; screen?: AppScreen; section?: string };

/** HANNAH OS search, injected when the desktop bridge is wired: returns actions it can propose. */
export type HannahActionSearch = (query: string, signal: AbortSignal) => Promise<Array<{ id: string; title: string; description?: string }>>;

export const MAX_PER_GROUP = 8;
export const SOURCE_TIMEOUT_MS = 4_000;
const SNIPPET = 120;

const SERVER_KINDS: SearchKind[] = ["project", "task", "skill", "bot", "device", "memory", "routine", "artifact"];
const SERVER_SCREENS = new Set<AppScreen>(["conversation", "workforce", "skills", "devices", "routines", "artifacts"]);

const normalize = (text: string) => text.toLowerCase().replace(/\s+/g, " ").trim();
const words = (query: string) => normalize(query).split(" ").filter(Boolean);

/** Every word of the query appears in the title, snippet or keywords. */
export function matches(hit: Pick<SearchHit, "title" | "snippet" | "keywords">, query: string) {
  const haystack = normalize([hit.title, hit.snippet || "", ...(hit.keywords || [])].join(" "));
  return words(query).every((word) => haystack.includes(word));
}

/** 0 exact title, 1 title starts with the query, 2 a title word starts with it, 3 title contains it, 4 matched elsewhere. */
export function titleRank(title: string, query: string) {
  const lower = normalize(title);
  const needle = normalize(query);
  if (!needle) return 4;
  if (lower === needle) return 0;
  if (lower.startsWith(needle)) return 1;
  if (lower.split(/[^a-z0-9]+/).some((word) => word && word.startsWith(needle))) return 2;
  if (lower.includes(needle)) return 3;
  return 4;
}

/** A short excerpt around the first query word, with anything that looks like a secret left out. */
export function excerpt(text: string, query: string) {
  const flat = text.replace(/\s+/g, " ").trim();
  if (secretIn(flat)) return "";
  const at = Math.max(0, flat.toLowerCase().indexOf(words(query)[0] || ""));
  const start = Math.max(0, at - 30);
  const slice = flat.slice(start, start + SNIPPET);
  return `${start > 0 ? "…" : ""}${slice}${start + SNIPPET < flat.length ? "…" : ""}`;
}

const screenTitle = (screen: AppScreen) => ROUTE_TITLES[screen].replace(/\s*·\s*HANNAH$/, "");

// ---------- sources ----------

/** The app's screens, named as their page titles. */
export function screensSource(screens: AppScreen[] = (Object.keys(ROUTE_TITLES) as Array<AppScreen | "not-found">).filter((screen): screen is AppScreen => screen !== "not-found" && screen !== "landing")): SearchSource {
  return {
    id: "screens",
    kinds: ["screen"],
    search: (query) => screens
      .map((screen): SearchHit => ({ kind: "screen", id: screen, title: screenTitle(screen), keywords: [screen], target: { type: "navigate", screen } }))
      .filter((hit) => matches(hit, query)),
  };
}

/** Settings sections from the list the app passes in. */
export function settingsSource(entries: SettingsEntry[]): SearchSource {
  return {
    id: "settings",
    kinds: ["setting"],
    search: (query) => entries
      .map((entry): SearchHit => ({ kind: "setting", id: entry.id, title: entry.title, snippet: entry.description, keywords: entry.keywords, target: { type: "navigate", screen: entry.screen || "settings", section: entry.section || entry.id } }))
      .filter((hit) => matches(hit, query)),
  };
}

export type DeviceReaders = {
  projects?: () => Array<{ id: string; name: string; instructions: string }>;
  projectChats?: () => Array<{ id: string; projectId: string; title: string }>;
  chat?: () => Array<{ id?: string; role: string; content: string }>;
  notes?: () => Array<{ id: string; content: string; sensitivity?: string; layer?: string }>;
};

const defaultReaders: Required<DeviceReaders> = {
  projects: () => Projects.list(),
  projectChats: () => Projects.chats(),
  chat: () => ChatHistory.load(),
  notes: () => MemoryService.list(),
};

/** Projects, saved chats, the open chat and notes (saved memories) already on this device. Sensitive notes, and projects or chats whose name looks like a secret, are left out. */
export function deviceSource(readers: DeviceReaders = {}): SearchSource {
  const read = { ...defaultReaders, ...readers };
  return {
    id: "device",
    kinds: ["project", "chat", "note"],
    search: (query) => {
      const hits: SearchHit[] = [];
      // Matched on the full text; the excerpt shown is cut around the match.
      const has = (...texts: string[]) => matches({ title: texts.join(" ") }, query);
      for (const project of read.projects()) {
        // A name that looks like a credential is never shown.
        if (secretIn(project.name || "") || !has(project.name, project.instructions)) continue;
        hits.push({ kind: "project", id: project.id, title: project.name, snippet: excerpt(project.instructions, query), target: { type: "navigate", screen: "conversation", id: project.id } });
      }
      for (const chat of read.projectChats()) {
        if (secretIn(chat.title || "") || !has(chat.title || "")) continue;
        hits.push({ kind: "chat", id: chat.id, title: chat.title || "Saved chat", snippet: "Saved chat in a project", target: { type: "navigate", screen: "conversation", id: chat.id } });
      }
      read.chat().forEach((message, index) => {
        if (message.role !== "user" && message.role !== "assistant") return;
        if (!has(message.content)) return;
        const title = excerpt(message.content, query);
        if (!title) return;
        hits.push({ kind: "chat", id: message.id || `open-chat-${index}`, title, snippet: message.role === "user" ? "You, in the open chat" : "HANNAH, in the open chat", target: { type: "navigate", screen: "conversation", ...(message.id ? { id: message.id } : {}) } });
      });
      for (const note of read.notes()) {
        if (note.sensitivity === "sensitive" || note.layer === "session" || !has(note.content)) continue;
        const title = excerpt(note.content, query);
        if (!title) continue;
        hits.push({ kind: "note", id: note.id, title, target: { type: "navigate", screen: "accountability", id: note.id } });
      }
      return hits;
    },
  };
}

type ServerResult = { kind: string; id: string; title: string; snippet?: string; target?: { screen?: string; id?: string } };

/** The signed-in account's records, from /api/search. Never called when signed out. */
export function accountSource(fetcher: typeof apiFetch = apiFetch): SearchSource {
  return {
    id: "account",
    kinds: SERVER_KINDS,
    search: async (query, signal) => {
      const response = await fetcher(apiUrl(`/api/search?${new URLSearchParams({ q: query, perKind: String(MAX_PER_GROUP) })}`), { signal });
      if (!response.ok) throw new Error(`Search answered ${response.status}.`);
      const body = (await response.json()) as { results?: ServerResult[]; groups?: Record<string, { status?: string }> };
      const failed = Object.entries(body.groups || {}).filter(([, group]) => group?.status === "unavailable").map(([kind]) => kind);
      const hits = (Array.isArray(body.results) ? body.results : [])
        .filter((item) => SERVER_KINDS.includes(item.kind as SearchKind) && typeof item.id === "string" && typeof item.title === "string")
        .map((item): SearchHit => {
          const screen = SERVER_SCREENS.has(item.target?.screen as AppScreen) ? (item.target!.screen as AppScreen) : "workforce";
          return { kind: item.kind as SearchKind, id: item.id, title: item.title, snippet: item.snippet || "", target: { type: "navigate", screen, id: item.target?.id || item.id } };
        });
      return Object.assign(hits, { unavailableKinds: failed as SearchKind[] });
    },
  };
}

/** HANNAH OS actions: selecting one opens Ask prefilled, so the plan and its approvals run there. */
export function hannahActionsSource(searchActions: HannahActionSearch): SearchSource {
  return {
    id: "hannah-os",
    kinds: ["action"],
    search: async (query, signal) => (await searchActions(query, signal))
      .filter((action) => action && typeof action.id === "string" && typeof action.title === "string")
      .map((action): SearchHit => ({ kind: "action", id: action.id, title: action.title, snippet: action.description, target: { type: "ask", prompt: action.title } })),
  };
}

// ---------- merging ----------

export type SearchOutcome = { query: string; groups: SearchGroup[] };

function withTimeout<T>(work: Promise<T>, ms: number, controller: AbortController): Promise<T> {
  return new Promise<T>((resolve, reject) => {
    const timer = setTimeout(() => { controller.abort(); reject(new Error("timed out")); }, ms);
    work.then((value) => { clearTimeout(timer); resolve(value); }, (error) => { clearTimeout(timer); reject(error); });
  });
}

/**
 * Run every source for the query and merge the results into groups by kind.
 * The same record from two sources (a project on this device and its synced
 * copy) is listed once, from the source listed first.
 */
export async function runSearch(query: string, sources: SearchSource[], { timeoutMs = SOURCE_TIMEOUT_MS, perGroup = MAX_PER_GROUP, signal }: { timeoutMs?: number; perGroup?: number; signal?: AbortSignal } = {}): Promise<SearchOutcome> {
  const text = query.trim().slice(0, 100);
  if (!text) return { query: text, groups: [] };
  const settled = await Promise.all(sources.map(async (source) => {
    const controller = new AbortController();
    const onAbort = () => controller.abort();
    // A search stopped before it started never fires "abort" again: stop this source now.
    if (signal?.aborted) controller.abort();
    else signal?.addEventListener("abort", onAbort);
    try {
      const hits = await withTimeout(Promise.resolve().then(() => source.search(text, controller.signal)), timeoutMs, controller);
      return { source, hits: Array.isArray(hits) ? hits : [], unavailable: ((hits as { unavailableKinds?: SearchKind[] }).unavailableKinds || []) };
    } catch {
      return { source, hits: [] as SearchHit[], unavailable: source.kinds };
    } finally {
      signal?.removeEventListener("abort", onAbort);
    }
  }));

  const unavailable = new Set<SearchKind>();
  const seen = new Set<string>();
  const byKind = new Map<SearchKind, Array<SearchResult & { order: number }>>();
  for (const { source, hits, unavailable: failed } of settled) {
    for (const kind of failed) unavailable.add(kind);
    hits.forEach((hit, order) => {
      if (!KIND_ORDER.includes(hit.kind) || !hit.title) return;
      const key = `${hit.kind}:${hit.id}`;
      if (seen.has(key)) return;
      seen.add(key);
      const list = byKind.get(hit.kind) || [];
      list.push({ ...hit, source: source.id, rank: titleRank(hit.title, text), order });
      byKind.set(hit.kind, list);
    });
  }

  const groups: SearchGroup[] = [];
  for (const kind of KIND_ORDER) {
    const list = byKind.get(kind) || [];
    if (!list.length && !unavailable.has(kind)) continue;
    list.sort((a, b) => a.rank - b.rank || a.order - b.order || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
    groups.push({ kind, label: KIND_LABELS[kind], status: unavailable.has(kind) ? "unavailable" : "ok", results: list.slice(0, perGroup).map(({ order: _order, ...result }) => result) });
  }
  return { query: text, groups };
}

export type UniversalSearchOptions = {
  settings?: SettingsEntry[];
  hannahOS?: HannahActionSearch | null;
  isSignedIn?: () => boolean;
  fetcher?: typeof apiFetch;
  readers?: DeviceReaders;
  screens?: AppScreen[];
};

/** The sources for this app: screens, settings, this device, the account when signed in, HANNAH OS when wired. */
export function buildSources(options: UniversalSearchOptions = {}): SearchSource[] {
  const sources = [screensSource(options.screens), settingsSource(options.settings || []), deviceSource(options.readers)];
  if ((options.isSignedIn || isAccountSession)()) sources.push(accountSource(options.fetcher));
  if (options.hannahOS) sources.push(hannahActionsSource(options.hannahOS));
  return sources;
}

export const UniversalSearch = {
  search(query: string, options: UniversalSearchOptions & { signal?: AbortSignal; timeoutMs?: number } = {}) {
    return runSearch(query, buildSources(options), { signal: options.signal, timeoutMs: options.timeoutMs });
  },
  /** Results in display order, flattened: the palette's keyboard order. */
  flatten(outcome: SearchOutcome) {
    return outcome.groups.flatMap((group) => group.results);
  },
};
