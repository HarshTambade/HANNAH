/**
 * Sync on-device data with the signed-in account, live.
 *
 * Each namespace is merged three ways: the copy from the last sync (base), this
 * device (local) and the account (remote). Something added or changed on one
 * side is kept; something deleted on one side and unchanged on the other is
 * deleted; when both sides changed the same item, the newer one wins (or this
 * device's, when neither has a timestamp). Writes use the server version, so a
 * concurrent sync from another device retries instead of overwriting it.
 *
 * Live: while signed in, visible and online, one long poll asks the server what
 * changed (GET /api/account/changes, server/account-changes.js) and syncs
 * exactly those namespaces, so a change on one device shows on the others
 * within seconds. A change made here is pushed about 1.5 seconds after its
 * namespace's change event. The full sync every 5 minutes and when the app is
 * hidden stays as the fallback, and is all there is on a server without the
 * change feed.
 *
 * What syncs, what stays on the device and why: docs/SYNC.md. Secrets
 * (provider keys, tokens, sessions) never go into a namespace; where a list
 * mixes the two (connectors), `pick` sends only the safe fields and `restore`
 * keeps this device's credentials.
 */
import { Account, AccountError, type AccountChanges } from "./Account";
import { ACCOUNT_EVENT, getAccountHint, isAccountSession } from "./api";
import { Diagnostics } from "./Diagnostics";
import { ACCOUNT_CHANGES_EVENT, SYNC_APPLIED_EVENT } from "./syncEvents";

type Item = Record<string, unknown>;
export type NamespaceName =
  | "memories" | "reminders" | "communitySkills" | "chatHistory" | "settings" | "automations" | "automationSchedules" | "projects" | "projectChats"
  | "knowledge" | "graphEntities" | "graphRelationships" | "personalization" | "userModel" | "preferences" | "plugins" | "marketplace" | "connectors" | "researchHistory";
type Namespace = {
  name: NamespaceName;
  label: string;
  storageKey?: string;
  /** Sync only these items of the list; the rest stay on this device. */
  filter?: (item: Item) => boolean;
  /** Keyed namespaces: the localStorage keys synced as one object. */
  keys?: string[];
  /** Keyed namespaces: also every key that starts with one of these. */
  prefixes?: string[];
  idOf?: (item: Item) => string | undefined;
  stampOf?: (item: Item) => number;
  /** Dispatched after sync writes here, and listened to for changes to push. */
  event: string;
  /** More events, for keyed namespaces whose keys belong to different services. */
  events?: string[];
  /** Most items kept (here and in the account). */
  limit?: number;
  /** The list grows at the end, so limits and the size budget keep the newest (last) items. */
  keepLast?: boolean;
  /** What of an item syncs; anything else (credentials, device state) stays here. */
  pick?: (item: Item) => Item;
  /** This device's item from a synced one, keeping what stays here. `here` is the item already on this device. */
  restore?: (synced: Item, here: Item | undefined) => Item;
};

const stamp = (...values: unknown[]) => Math.max(0, ...values.map((value) => (typeof value === "number" ? value : typeof value === "string" ? Date.parse(value) || 0 : 0)));
const byId = (item: Item) => (typeof item.id === "string" ? item.id : undefined);

/** Connector fields that follow the account. Client ids, secrets and tokens stay on the device that signed in. */
const CONNECTOR_SYNCED = ["id", "name", "url", "auth", "custom", "tools", "connectedAt"];
const CONNECTOR_DEVICE = ["clientId", "clientSecret", "authMethod", "accessToken", "refreshToken", "expiresAt", "needsSignIn"];
const only = (item: Item, fields: string[]) => Object.fromEntries(fields.filter((field) => item[field] !== undefined).map((field) => [field, item[field]]));

/**
 * A connector you added by address can carry its key in the address itself
 * (a sign-in-free URL with a secret path, a ?key= query or user:password@).
 * Those stay on this device. Exported for tests.
 */
export function connectorSyncs(item: Item) {
  if (!item.custom) return true;
  if (item.auth === "none") return false;
  try {
    const url = new URL(String(item.url));
    return !url.username && !url.password && !url.search && !url.hash;
  } catch {
    return false;
  }
}

/** Plugin fields that stay on each device: whether it is switched on here. */
const PLUGIN_DEVICE = ["enabled"];

// Keep in step with SYNC_NAMESPACES in server/accounts.js (AccountSyncLive.test.ts compares them).
export const SYNC_NAMESPACES: Namespace[] = [
  { name: "memories", label: "Memories", storageKey: "hannah.memory.v1", idOf: byId, stampOf: (item) => stamp(item.updatedAt, item.createdAt), event: "hannah:memory", limit: 500 },
  { name: "reminders", label: "Reminders", storageKey: "hannah.reminders.v1", idOf: byId, stampOf: (item) => stamp(item.firedAt, item.createdAt), event: "hannah:reminders", limit: 200 },
  { name: "communitySkills", label: "Community skills", storageKey: "hannah.communitySkills.v1", idOf: (item) => (item.manifest as Item | undefined)?.id as string, stampOf: (item) => stamp(item.installedAt), event: "hannah:community-skills", limit: 50 },
  { name: "chatHistory", label: "Chat history", storageKey: "hannah.chat.history.v1", idOf: byId, event: "hannah:chat-history", limit: 200, keepLast: true },
  // Saved automations and their schedules, so a routine runs on whichever device is open. Plain tasks in the same list stay local.
  { name: "automations", label: "Automations", storageKey: "hannah.tasks.v1", filter: (item) => item.kind === "workflow", idOf: byId, stampOf: (item) => stamp(item.updatedAt, item.createdAt), event: "hannah:automations", limit: 100 },
  { name: "automationSchedules", label: "Automation schedules", storageKey: "hannah.automations.v1", idOf: (item) => item.workflowId as string, stampOf: (item) => stamp(item.updatedAt, item.lastRunAt), event: "hannah:automations" },
  // The cloud provider and the model chosen for each provider follow you; on-device engines (chat mode, Ollama model) don't.
  { name: "settings", label: "Preferences", keys: ["hannah.budget.dailyUsd", "hannah.guardian.strictness.v1", "hannah.cloudProvider", "hannah.voiceEnabled", "hannah.voice.settings.v1", "hannah.speechLanguage", "hannah.specialists.v1", "hannah.chat.team", "hannah.routing.v1", "hannah.chat.current.v1"], prefixes: ["hannah.cloudModel:", "hannah.cloudModel.chosen:"], event: "hannah:settings" },
  // Memory settings, how the companion shows, and the daily briefing's sections and place.
  { name: "preferences", label: "Memory, companion and briefing settings", keys: ["hannah.memory.settings.v1", "hannah.companion.prefs", "hannah.companion.lastShown", "hannah.briefing.v1"], event: "hannah:memory-settings", events: ["hannah:companion-prefs", "hannah:briefing"] },
  // The personal knowledge graph: people, places and projects, and how they relate.
  { name: "graphEntities", label: "Knowledge graph", storageKey: "hannah.pkg.entities.v1", idOf: byId, stampOf: (item) => stamp(item.updatedAt, item.createdAt), event: "hannah:knowledge-graph", limit: 1000 },
  { name: "graphRelationships", label: "Knowledge graph links", storageKey: "hannah.pkg.relationships.v1", idOf: byId, stampOf: (item) => stamp(item.createdAt), event: "hannah:knowledge-graph", limit: 2000 },
  // Style feedback (liked, edited replies) and the user model built from long-term memories.
  { name: "personalization", label: "Style feedback", storageKey: "hannah.personalization.v1", idOf: byId, stampOf: (item) => stamp(item.at), event: "hannah:personalization", limit: 200, keepLast: true },
  { name: "userModel", label: "User model", keys: ["hannah.userModel"], event: "hannah:user-model" },
  // Installed plugins (manifests only; they declare no secrets) and marketplace agents and skills.
  // Whether a plugin is on is decided on each device: one installed elsewhere that asks for any permission arrives switched off here.
  {
    name: "plugins", label: "Plugins", storageKey: "hannah.plugins.v1", idOf: byId, stampOf: (item) => stamp(item.installedAt), event: "hannah:plugins", limit: 500,
    pick: (item) => Object.fromEntries(Object.entries(item).filter(([field]) => !PLUGIN_DEVICE.includes(field))),
    restore: (synced, here) => {
      const asks = Array.isArray(synced.permissions) && synced.permissions.length > 0;
      return { ...synced, enabled: here ? here.enabled !== false : !asks };
    },
  },
  { name: "marketplace", label: "Marketplace agents and skills", keys: ["hannah.marketplace.v1"], event: "hannah:marketplace" },
  // Which connectors you added; each device signs in to them itself. One whose address may hold its key stays here (connectorSyncs).
  {
    name: "connectors", label: "Connectors", storageKey: "hannah.connectors.v1", filter: connectorSyncs, idOf: byId, stampOf: (item) => stamp(item.connectedAt), event: "hannah:connectors", limit: 100,
    pick: (item) => only(item, CONNECTOR_SYNCED),
    restore: (synced, here) => {
      // This device's sign-in is only ever sent to the address it signed in to: an address changed elsewhere signs in again.
      const sameService = Boolean(here) && here!.url === synced.url && here!.auth === synced.auth;
      const kept = sameService ? only(here!, CONNECTOR_DEVICE) : {};
      // A connector added on another device needs signing in here, unless it needs no sign-in.
      const needsSignIn = sameService ? here!.needsSignIn === true : synced.auth !== "none";
      const { needsSignIn: _drop, ...rest } = kept;
      return { ...synced, ...rest, ...(needsSignIn ? { needsSignIn: true } : {}) };
    },
  },
  { name: "researchHistory", label: "Research history", storageKey: "hannah.research.history.v1", idOf: byId, stampOf: (item) => stamp(item.createdAt), event: "hannah:research-history", limit: 30 },
  // Large lists last, so a slow one can't hold up the rest. Each is trimmed to the size budget below rather than refused.
  { name: "knowledge", label: "Knowledge documents", storageKey: "hannah.knowledge.v1", idOf: byId, stampOf: (item) => stamp(item.addedAt), event: "hannah:knowledge", keepLast: true },
  // Projects and their saved chats (Projects.ts).
  { name: "projects", label: "Projects", storageKey: "hannah.projects.v1", idOf: byId, stampOf: (item) => stamp(item.updatedAt, item.createdAt), event: "hannah:projects", limit: 50 },
  { name: "projectChats", label: "Project chats", storageKey: "hannah.projectChats.v1", idOf: byId, stampOf: (item) => stamp(item.updatedAt, item.createdAt), event: "hannah:projects", limit: 40 },
];

/**
 * The server refuses a namespace over 1 MB. A list is trimmed to this many
 * bytes for the account (newest items first); what doesn't fit stays on this
 * device and is shown as "kept here" in Settings → Account.
 */
export const SYNC_BUDGET_BYTES = 900_000;

const BASE_PREFIX = "hannah.sync.base.";
export const SYNC_STATUS_KEY = "hannah.sync.status.v1";
export const SYNC_EVENT = "hannah:sync";
/** Live sync's state changed; read it with liveSyncState(). */
export const LIVE_SYNC_EVENT = "hannah:sync-live";
/** A change made here goes out this long after its last change event… */
export const PUSH_DELAY_MS = 1_500;
/** …and at most this long after the first, even while changes keep coming. */
const PUSH_MAX_DELAY_MS = 10_000;
const FALLBACK_MS = 5 * 60 * 1000;
const RETRY_MS = [2_000, 5_000, 15_000, 30_000, 60_000];
const SHORT_WAIT_SECONDS = 8;

export type NamespaceStatus = { at: number; ok: boolean; message?: string; count?: number; /** Items kept on this device only, over the size budget. */ held?: number };
export type SyncStatus = { at: number; ok: boolean; message: string; counts?: Record<string, number>; namespaces?: Partial<Record<NamespaceName, NamespaceStatus>> };

function readJson<T>(key: string, fallback: T): T {
  try {
    const raw = window.localStorage.getItem(key);
    return raw === null ? fallback : (JSON.parse(raw) as T);
  } catch {
    return fallback;
  }
}

function writeJson(key: string, value: unknown): boolean {
  try {
    window.localStorage.setItem(key, JSON.stringify(value));
    return true;
  } catch {
    // Storage full or blocked.
    return false;
  }
}

/** This device couldn't store what sync merged. The base stays as it was, so nothing here reads as deleted next time. */
export class StorageFullError extends Error {
  constructor() {
    super("This device's storage is full, so changes from your other devices couldn't be saved here. Remove some documents or old chats.");
  }
}

function dispatch(event: Event) {
  try {
    window.dispatchEvent(event);
  } catch {
    // No window events.
  }
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** Three-way merge of id-keyed lists. Exported for tests. */
export function mergeLists(base: Item[], local: Item[], remote: Item[], idOf: (item: Item) => string | undefined, stampOf: (item: Item) => number = () => 0): Item[] {
  const index = (items: Item[]) => new Map(items.map((item) => [idOf(item), item] as const).filter((entry): entry is [string, Item] => Boolean(entry[0])));
  const b = index(base);
  const l = index(local);
  const r = index(remote);
  const ids = new Set([...l.keys(), ...r.keys()]);
  const order: string[] = [];
  for (const id of [...l.keys(), ...r.keys()]) if (!order.includes(id)) order.push(id);
  const merged = new Map<string, Item>();
  for (const id of ids) {
    const was = b.get(id);
    const mine = l.get(id);
    const theirs = r.get(id);
    if (mine && theirs) {
      if (same(mine, theirs)) merged.set(id, mine);
      else if (was && same(mine, was)) merged.set(id, theirs);
      else if (was && same(theirs, was)) merged.set(id, mine);
      else merged.set(id, stampOf(theirs) > stampOf(mine) ? theirs : mine);
    } else if (mine) {
      // Missing remotely: deleted there if it existed at the last sync and we didn't change it.
      if (!(was && same(mine, was))) merged.set(id, mine);
    } else if (theirs) {
      if (!(was && same(theirs, was))) merged.set(id, theirs);
    }
  }
  return order.filter((id) => merged.has(id)).map((id) => merged.get(id)!);
}

/** Three-way merge of a flat key/value object. Exported for tests. */
export function mergeObjects(base: Record<string, unknown>, local: Record<string, unknown>, remote: Record<string, unknown>) {
  const result: Record<string, unknown> = {};
  for (const key of new Set([...Object.keys(local), ...Object.keys(remote), ...Object.keys(base)])) {
    const changedLocally = !same(local[key], base[key]);
    const value = changedLocally ? local[key] : remote[key];
    if (value !== undefined && value !== null) result[key] = value;
  }
  return result;
}

const encoder = typeof TextEncoder !== "undefined" ? new TextEncoder() : null;
const sizeOf = (value: unknown) => {
  const text = JSON.stringify(value) ?? "";
  return encoder ? encoder.encode(text).length : text.length * 3;
};

/**
 * The items that fit in `maxBytes` as a JSON array, in their original order.
 * Newest first (the start of the list, or the end with `keepLast`); an item
 * too big to fit is skipped so smaller ones after it still go. Exported for tests.
 */
export function fitToBudget(items: Item[], maxBytes: number, keepLast = false, first?: (item: Item) => boolean): Item[] {
  const order = items.map((_, index) => index);
  if (keepLast) order.reverse();
  // Items the account already holds go first: dropping one here would read as a deletion on the device that sent it.
  if (first) order.sort((a, b) => Number(first(items[b])) - Number(first(items[a])));
  const kept = new Set<number>();
  let total = 2;
  for (const index of order) {
    const size = sizeOf(items[index]) + 1;
    if (total + size > maxBytes) continue;
    total += size;
    kept.add(index);
  }
  return kept.size === items.length ? items : items.filter((_, index) => kept.has(index));
}

function storageKeys(): string[] {
  const store = window.localStorage as Partial<Storage>;
  if (typeof store.key !== "function" || typeof store.length !== "number") return [];
  const keys: string[] = [];
  for (let index = 0; index < store.length; index += 1) {
    const key = store.key(index);
    if (key) keys.push(key);
  }
  return keys;
}

function keyedKeys(ns: Namespace): string[] {
  const prefixed = ns.prefixes ? storageKeys().filter((key) => ns.prefixes!.some((prefix) => key.startsWith(prefix))) : [];
  return [...ns.keys!, ...prefixed];
}

function readLocal(ns: Namespace): unknown {
  if (ns.keys) {
    const values: Record<string, string> = {};
    for (const key of keyedKeys(ns)) {
      try {
        const value = window.localStorage.getItem(key);
        if (value !== null) values[key] = value;
      } catch {
        // Skip unreadable keys.
      }
    }
    return values;
  }
  const value = readJson<unknown>(ns.storageKey!, []);
  let list = Array.isArray(value) ? (value as Item[]) : [];
  if (ns.filter) list = list.filter(ns.filter);
  return ns.pick ? list.map(ns.pick) : list;
}

/** Set while sync writes here, so its own change events aren't pushed back. */
let applying = 0;

function writeLocal(ns: Namespace, value: unknown) {
  let written: string[];
  if (ns.keys) {
    const values = value as Record<string, string>;
    const owned = (key: string) => ns.keys!.includes(key) || Boolean(ns.prefixes?.some((prefix) => key.startsWith(prefix)));
    written = [...new Set([...keyedKeys(ns), ...Object.keys(values).filter(owned)])];
    let failed = false;
    for (const key of written) {
      try {
        if (typeof values[key] === "string") window.localStorage.setItem(key, values[key]);
        else window.localStorage.removeItem(key);
      } catch {
        failed = true;
      }
    }
    if (failed) throw new StorageFullError();
  } else {
    const current = readJson<unknown>(ns.storageKey!, []);
    const currentList = Array.isArray(current) ? (current as Item[]) : [];
    let items = value as Item[];
    if (ns.restore) {
      const here = new Map(currentList.map((item) => [ns.idOf!(item), item] as const));
      items = items.map((item) => ns.restore!(item, here.get(ns.idOf!(item))));
    }
    if (ns.filter) items = [...items, ...currentList.filter((item) => !ns.filter!(item))];
    if (!writeJson(ns.storageKey!, items)) throw new StorageFullError();
    written = [ns.storageKey!];
  }
  applying += 1;
  try {
    // Services drop their caches first, then screens re-read.
    dispatch(new CustomEvent(SYNC_APPLIED_EVENT, { detail: { namespace: ns.name, keys: written } }));
    for (const name of [ns.event, ...(ns.events ?? [])]) dispatch(new Event(name));
  } finally {
    applying -= 1;
  }
}

type BaseRecord = { value: unknown; version: number };
const readBase = (ns: Namespace) => readJson<BaseRecord>(BASE_PREFIX + ns.name, { value: ns.keys ? {} : [], version: 0 });

async function syncNamespace(ns: Namespace, attempt = 0): Promise<{ count: number; held: number }> {
  const baseRecord = readBase(ns);
  const local = readLocal(ns);
  const remote = await Account.readData<unknown>(ns.name);
  let merged: unknown;
  let outgoing: unknown;
  if (ns.keys) {
    merged = mergeObjects(baseRecord.value as Record<string, unknown>, local as Record<string, unknown>, (remote.value as Record<string, unknown>) || {});
    outgoing = merged;
  } else {
    const remoteList = Array.isArray(remote.value) ? (remote.value as Item[]) : [];
    // Items without ids (old chat messages) can't be merged one by one: take the account's list when nothing changed
    // here since the last sync, else this device's. (Always this device's would have two devices overwrite each other forever.)
    const allIds = [...(local as Item[]), ...remoteList].every((item) => ns.idOf!(item));
    let list = allIds
      ? mergeLists(baseRecord.value as Item[], local as Item[], remoteList, ns.idOf!, ns.stampOf)
      : remote.value !== null && same(local, baseRecord.value) ? remoteList : (local as Item[]);
    if (ns.limit) list = ns.keepLast ? list.slice(-ns.limit) : list.slice(0, ns.limit);
    merged = list;
    const inAccount = new Set(remoteList.map((item) => ns.idOf!(item)).filter(Boolean));
    outgoing = fitToBudget(list, SYNC_BUDGET_BYTES, ns.keepLast, (item) => inAccount.has(ns.idOf!(item)));
  }
  if (!same(merged, local)) writeLocal(ns, merged);
  let version = remote.version;
  if (!same(outgoing, remote.value)) {
    try {
      version = (await Account.writeData(ns.name, outgoing, remote.version)).version;
    } catch (error) {
      if (error instanceof AccountError && error.status === 409 && attempt < 2) return syncNamespace(ns, attempt + 1);
      throw error;
    }
  }
  // The base is what the account holds, so items kept only here count as added here next time.
  writeJson(BASE_PREFIX + ns.name, { value: outgoing, version });
  const count = Array.isArray(merged) ? merged.length : Object.keys(merged as object).length;
  return { count, held: Array.isArray(merged) ? merged.length - (outgoing as Item[]).length : 0 };
}

let running: Promise<SyncStatus> | null = null;
let queued: Set<NamespaceName> | null = null;
let queuedRun: Promise<SyncStatus> | null = null;

async function runSync(namespaces: Namespace[]): Promise<SyncStatus> {
  const previous = lastSyncStatus();
  const statuses: Partial<Record<NamespaceName, NamespaceStatus>> = { ...(previous?.namespaces ?? {}) };
  const counts: Record<string, number> = { ...(previous?.counts ?? {}) };
  let failure: string | null = null;
  for (const ns of namespaces) {
    try {
      const { count, held } = await syncNamespace(ns);
      counts[ns.name] = count;
      statuses[ns.name] = { at: Date.now(), ok: true, count, ...(held ? { held } : {}) };
    } catch (error) {
      const message = error instanceof Error ? error.message : "Sync failed.";
      statuses[ns.name] = { ...statuses[ns.name], at: Date.now(), ok: false, message };
      failure ??= `${ns.label}: ${message}`;
      // Signed out or the server is gone: the other namespaces would fail the same way.
      if (error instanceof AccountError && (error.status === 401 || error.status === 0 || error.status === 503)) break;
    }
  }
  const status: SyncStatus = failure
    ? { at: Date.now(), ok: false, message: failure, counts, namespaces: statuses }
    : { at: Date.now(), ok: true, message: "Synced", counts, namespaces: statuses };
  if (failure) Diagnostics.log("warn", "sync", `Account sync failed: ${failure}`);
  writeJson(SYNC_STATUS_KEY, status);
  dispatch(new Event(SYNC_EVENT));
  return status;
}

/**
 * Sync every namespace, or only `names`. Safe to call often: a call while a
 * sync runs is queued for right after it (calls in the meantime join the queue),
 * so a change that arrives mid-run is never missed.
 */
export function syncNow(names?: readonly string[]): Promise<SyncStatus> {
  if (!isAccountSession()) return Promise.resolve({ at: Date.now(), ok: false, message: "Sign in to sync." });
  const wanted = names ? SYNC_NAMESPACES.filter((ns) => names.includes(ns.name)) : SYNC_NAMESPACES;
  if (!wanted.length) return Promise.resolve(lastSyncStatus() ?? { at: Date.now(), ok: true, message: "Nothing to sync." });
  if (!running) {
    running = runSync(wanted).finally(() => {
      running = null;
    });
    return running;
  }
  queued ??= new Set();
  for (const ns of wanted) queued.add(ns.name);
  queuedRun ??= running.catch(() => undefined).then(() => {
    const next = [...(queued ?? [])];
    queued = null;
    queuedRun = null;
    return syncNow(next);
  });
  return queuedRun;
}

export function lastSyncStatus(): SyncStatus | null {
  return readJson<SyncStatus | null>(SYNC_STATUS_KEY, null);
}

/** Forget sync bases, for example after signing out, so another account starts clean. */
export function resetSyncState() {
  for (const ns of SYNC_NAMESPACES) {
    try {
      window.localStorage.removeItem(BASE_PREFIX + ns.name);
    } catch {
      // Best effort.
    }
  }
  try {
    window.localStorage.removeItem(SYNC_STATUS_KEY);
  } catch {
    // Best effort.
  }
}

// ——— Pushing changes made here ———

const pendingPush = new Set<NamespaceName>();
let pushTimer: ReturnType<typeof setTimeout> | undefined;
let pushFirstAt = 0;

function flushPush() {
  if (pushTimer !== undefined) clearTimeout(pushTimer);
  pushTimer = undefined;
  pushFirstAt = 0;
  const names = [...pendingPush];
  pendingPush.clear();
  if (names.length && isAccountSession()) void syncNow(names);
}

/** A namespace changed here: push it shortly, once the changes settle. Exported for tests. */
export function schedulePush(names: NamespaceName[], delayMs = PUSH_DELAY_MS) {
  if (applying || !names.length || !isAccountSession()) return;
  for (const name of names) pendingPush.add(name);
  const now = Date.now();
  pushFirstAt ||= now;
  if (pushTimer !== undefined) clearTimeout(pushTimer);
  pushTimer = setTimeout(flushPush, Math.max(0, Math.min(delayMs, pushFirstAt + PUSH_MAX_DELAY_MS - now)));
}

function listenForLocalChanges() {
  const byEvent = new Map<string, NamespaceName[]>();
  for (const ns of SYNC_NAMESPACES) {
    for (const event of [ns.event, ...(ns.events ?? [])]) byEvent.set(event, [...(byEvent.get(event) ?? []), ns.name]);
  }
  const listeners = [...byEvent].map(([event, names]) => [event, () => schedulePush(names)] as const);
  for (const [event, listener] of listeners) window.addEventListener(event, listener);
  return () => {
    for (const [event, listener] of listeners) window.removeEventListener(event, listener);
  };
}

// ——— Hearing about changes made elsewhere ———

export type LiveSyncState =
  /** Signed out, or sync isn't running. */
  | "off"
  | "connecting"
  /** Waiting on the change feed: changes elsewhere arrive within seconds. */
  | "live"
  /** HANNAH is in the background; it catches up when you come back. */
  | "paused"
  | "offline"
  /** The last request failed; trying again at `retryAt`. */
  | "retrying"
  /** This server has no change feed (older version); the 5-minute sync still runs. */
  | "unavailable";
export type LiveSync = { state: LiveSyncState; retryAt?: number; lastChangeAt?: number };

let live: LiveSync = { state: "off" };

export function liveSyncState(): LiveSync {
  return live;
}

function setLive(next: LiveSync) {
  if (same(next, live)) return;
  live = next;
  dispatch(new Event(LIVE_SYNC_EVENT));
}

const sleep = (ms: number, signal: AbortSignal) => new Promise<void>((resolve) => {
  const timer = setTimeout(resolve, ms);
  signal.addEventListener("abort", () => { clearTimeout(timer); resolve(); }, { once: true });
});

/** Act on what the change feed reported. Exported for tests. */
export async function applyChanges(changes: AccountChanges) {
  const names = changes.reset ? SYNC_NAMESPACES.map((ns) => ns.name) : changes.namespaces;
  // Skip a namespace this device already has at that version (usually its own write coming back).
  const stale = SYNC_NAMESPACES.filter((ns) => names.includes(ns.name) && (changes.reset || changes.versions?.[ns.name] === undefined || readBase(ns).version !== changes.versions[ns.name]));
  if (names.length) dispatch(new CustomEvent(ACCOUNT_CHANGES_EVENT, { detail: { namespaces: names } }));
  if (stale.length) await syncNow(stale.map((ns) => ns.name));
}

type LiveOptions = { waitSeconds?: number };

/**
 * One long-poll loop while signed in, visible and online. Pauses when hidden
 * or offline and resumes (catching up at once) on focus, when visible again or
 * back online. Backs off on errors. Returns the stop function.
 */
function startLiveLoop(options: LiveOptions = {}) {
  let waitSeconds = options.waitSeconds ?? 25;
  let seq: number | null = null;
  let caughtUp = false;
  let controller: AbortController | null = null;
  let looping = false;
  let stopped = false;
  let unavailable = false;
  /** The server refused this session (signed out elsewhere): wait for the next sign-in. */
  let refused = false;
  let failures = 0;

  const visible = () => typeof document === "undefined" || document.visibilityState !== "hidden";
  const online = () => typeof navigator === "undefined" || navigator.onLine !== false;
  const idleState = (): LiveSyncState => (!isAccountSession() ? "off" : unavailable ? "unavailable" : !online() ? "offline" : !visible() ? "paused" : live.state);
  const canRun = () => !stopped && !unavailable && !refused && isAccountSession() && visible() && online();

  async function request(since: number | null, signal: AbortSignal) {
    // The server answers within waitSeconds; give up a little after that.
    const timeout = new AbortController();
    const onAbort = () => timeout.abort();
    signal.addEventListener("abort", onAbort, { once: true });
    const timer = setTimeout(() => timeout.abort(), (since === null ? 15 : waitSeconds + 15) * 1000);
    try {
      return await Account.changes(since, timeout.signal, waitSeconds);
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", onAbort);
    }
  }

  async function loop() {
    if (looping) return;
    looping = true;
    try {
      while (canRun()) {
        const current = new AbortController();
        controller = current;
        try {
          if (seq === null) {
            setLive({ ...live, state: "connecting", retryAt: undefined });
            const start = await request(null, current.signal);
            seq = start.seq;
            // From here on nothing is missed: catch up on everything once.
            await syncNow();
            caughtUp = true;
          } else {
            setLive({ ...live, state: "live", retryAt: undefined });
            const changes = await request(seq, current.signal);
            if (changes.namespaces.length || changes.reset) {
              setLive({ ...live, lastChangeAt: Date.now() });
              await applyChanges(changes);
            }
            seq = changes.seq;
          }
          failures = 0;
        } catch (error) {
          if (current.signal.aborted) break;
          if (!caughtUp) {
            caughtUp = true;
            void syncNow();
          }
          if (error instanceof AccountError && error.status === 404) {
            unavailable = true;
            break;
          }
          if (error instanceof AccountError && (error.status === 401 || error.status === 403)) {
            refused = true;
            break;
          }
          // A host that ends requests sooner than the wait (a gateway timeout): wait less per request.
          if (error instanceof AccountError && (error.status === 502 || error.status === 504) && waitSeconds > SHORT_WAIT_SECONDS) {
            waitSeconds = SHORT_WAIT_SECONDS;
            continue;
          }
          failures += 1;
          const wait = RETRY_MS[Math.min(failures, RETRY_MS.length) - 1];
          setLive({ ...live, state: "retrying", retryAt: Date.now() + wait });
          await sleep(wait, current.signal);
        }
      }
    } finally {
      looping = false;
      controller = null;
    }
    if (stopped) return;
    // Paused and resumed before this loop noticed: carry on.
    if (canRun()) {
      void loop();
      return;
    }
    const state = idleState();
    setLive({ ...live, state: state === "live" || state === "connecting" || state === "retrying" ? "off" : state, retryAt: undefined });
  }

  const pause = () => {
    controller?.abort();
    setLive({ ...live, state: idleState(), retryAt: undefined });
  };
  const resume = () => {
    if (canRun()) void loop();
    else setLive({ ...live, state: idleState() });
  };
  const onVisibility = () => {
    if (visible()) resume();
    else pause();
  };
  const onOffline = () => pause();
  const who = () => (isAccountSession() ? getAccountHint()?.email ?? "" : null);
  let account = who();
  const onAccount = () => {
    const next = who();
    if (next === account) {
      resume();
      return;
    }
    // Another account (or none): start over from its own seq.
    account = next;
    controller?.abort();
    seq = null;
    caughtUp = false;
    unavailable = false;
    refused = false;
    failures = 0;
    setTimeout(resume, 0);
  };

  document.addEventListener("visibilitychange", onVisibility);
  window.addEventListener("focus", resume);
  window.addEventListener("online", resume);
  window.addEventListener("offline", onOffline);
  window.addEventListener(ACCOUNT_EVENT, onAccount);
  resume();
  return {
    /** Whether the loop will do (or did) the first full sync itself. */
    running: () => looping,
    stop() {
      stopped = true;
      controller?.abort();
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("focus", resume);
      window.removeEventListener("online", resume);
      window.removeEventListener("offline", onOffline);
      window.removeEventListener(ACCOUNT_EVENT, onAccount);
      setLive({ state: "off" });
    },
  };
}

/**
 * Live sync while signed in and visible, pushes shortly after each change
 * here, and the fallback: a full sync every 5 minutes while visible and when
 * the app is hidden. Returns the stop function.
 */
export function startAccountSync(options: LiveOptions = {}) {
  const tick = () => {
    if (isAccountSession() && document.visibilityState === "visible") void syncNow();
  };
  const onHide = () => {
    if (document.visibilityState !== "hidden" || !isAccountSession()) return;
    // Send what's waiting now; the full sync covers anything without a change event.
    flushPush();
    void syncNow();
  };
  const loop = startLiveLoop(options);
  // The live loop does the first full sync once it knows where the feed starts; without it, sync now.
  if (!loop.running()) tick();
  const timer = window.setInterval(tick, FALLBACK_MS);
  const stopListening = listenForLocalChanges();
  document.addEventListener("visibilitychange", onHide);
  return () => {
    loop.stop();
    stopListening();
    window.clearInterval(timer);
    document.removeEventListener("visibilitychange", onHide);
    if (pushTimer !== undefined) clearTimeout(pushTimer);
    pushTimer = undefined;
    pendingPush.clear();
  };
}
