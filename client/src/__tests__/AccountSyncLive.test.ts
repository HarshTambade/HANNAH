/**
 * Live account sync, end to end: this file's app instance is "the phone",
 * signed in to the real HANNAH server with an in-memory database. "The laptop"
 * is the same account over plain HTTP, so the phone's live loop can run in the
 * background without two app instances sharing one `window`.
 */
import { createRequire } from "node:module";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";

const net = vi.hoisted(() => ({ baseUrl: "", cookie: "", signedIn: true }));

vi.mock("../services/api", () => ({
  ACCOUNT_EVENT: "hannah:account",
  getAccountHint: () => (net.signedIn ? { email: "live@example.com", displayName: "" } : null),
  setAccountHint: () => undefined,
  usesBearerSession: () => false,
  isAccountSession: () => net.signedIn,
  apiUrl: (path: string) => path,
  apiFetch: (url: string, init: RequestInit = {}) => fetch(`${net.baseUrl}${url}`, { method: init.method, body: init.body, signal: init.signal, headers: { ...(init.headers as Record<string, string>), Cookie: net.cookie } }),
}));

const require = createRequire(import.meta.url);
let server: { close: () => void; address: () => { port: number } } | undefined;

function memoryStorage() {
  const store = new Map<string, string>();
  return {
    get length() { return store.size; },
    key: (index: number) => [...store.keys()][index] ?? null,
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value); },
    removeItem: (key: string) => { store.delete(key); },
    clear: () => store.clear(),
  };
}

let page: EventTarget & { localStorage: ReturnType<typeof memoryStorage> };
let doc: EventTarget & { visibilityState: "visible" | "hidden" };

function freshPage() {
  page = Object.assign(new EventTarget(), { localStorage: memoryStorage(), setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval });
  doc = Object.assign(new EventTarget(), { visibilityState: "visible" as "visible" | "hidden" });
  vi.stubGlobal("window", page);
  vi.stubGlobal("document", doc);
}

type Sync = typeof import("../services/AccountSync");
async function load(): Promise<Sync> {
  vi.resetModules();
  return import("../services/AccountSync");
}

/** "The laptop": the same account straight over HTTP. */
async function laptop(path: string, init: RequestInit = {}) {
  const response = await fetch(`${net.baseUrl}/api${path}`, { ...init, headers: { "Content-Type": "application/json", Cookie: net.cookie } });
  return { status: response.status, body: await response.json() };
}
async function laptopWrites(namespace: string, value: unknown) {
  const current = await laptop(`/account/data/${namespace}`);
  const written = await laptop(`/account/data/${namespace}`, { method: "PUT", body: JSON.stringify({ value, baseVersion: current.body.version }) });
  expect(written.status).toBe(200);
  return written.body;
}

const read = (key: string) => JSON.parse(page.localStorage.getItem(key) || "null");
async function eventually<T>(check: () => T | Promise<T>, timeoutMs = 8_000): Promise<T> {
  const until = Date.now() + timeoutMs;
  for (;;) {
    try {
      const value = await check();
      if (value) return value;
    } catch (error) {
      if (Date.now() > until) throw error;
    }
    if (Date.now() > until) throw new Error("Timed out waiting.");
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
}

beforeAll(async () => {
  process.env.HANNAH_API_TOKEN = "account-sync-live-test-token-0123456789-abc";
  process.env.DATABASE_URL = "sqlite::memory:";
  process.env.HANNAH_VAULT_KEY = "f".repeat(64);
  const app = require("../../../server/index.js");
  server = app.listen(0, "127.0.0.1");
  await new Promise((resolve) => (server as unknown as { once: (event: string, fn: () => void) => void }).once("listening", () => resolve(undefined)));
  net.baseUrl = `http://127.0.0.1:${server!.address().port}`;
});

afterAll(async () => {
  server?.close();
  await require("../../../server/db").resetDatabase();
});

let accounts = 0;
let stop: (() => void) | undefined;
beforeEach(async () => {
  accounts += 1;
  const response = await fetch(`${net.baseUrl}/api/account/register`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: `live${accounts}@example.com`, password: "correct horse battery" }) });
  expect(response.status).toBe(200);
  net.cookie = response.headers.get("set-cookie")!.split(";")[0];
  net.signedIn = true;
  freshPage();
});

afterEach(() => {
  stop?.();
  stop = undefined;
});

describe("the namespace lists", () => {
  it("are the same on the client and the server", async () => {
    const { SYNC_NAMESPACES } = await load();
    const server = require("../../../server/accounts.js").SYNC_NAMESPACES as Set<string>;
    expect(SYNC_NAMESPACES.map((ns) => ns.name).sort()).toEqual([...server].sort());
  });

  it("never carry a secret or this device's own state", async () => {
    const { SYNC_NAMESPACES } = await load();
    const synced = SYNC_NAMESPACES.flatMap((ns) => [ns.storageKey, ...(ns.keys ?? []), ...(ns.prefixes ?? [])]).filter(Boolean) as string[];
    const forbidden = [/session/i, /credential/i, /rememberedKey/i, /^hannah\.account\./, /deviceId|^hannah\.device\./, /wakeWord/, /perception/, /hardware/, /diagnostics/, /window/, /ollama/, /phoneBridge/, /pap\./, /^hannah\.sync\./];
    for (const key of synced) for (const pattern of forbidden) expect(key, `${key} matches ${pattern}`).not.toMatch(pattern);
  });
});

describe("size budget", () => {
  it("keeps the newest items that fit, in order, and skips one too big", async () => {
    const { fitToBudget } = await load();
    const items = [{ id: "a", text: "x".repeat(40) }, { id: "b", text: "x".repeat(400) }, { id: "c", text: "x".repeat(40) }];
    expect(fitToBudget(items, 10_000)).toBe(items);
    expect(fitToBudget(items, 200).map((item) => item.id)).toEqual(["a", "c"]);
    expect(fitToBudget(items, 70, true).map((item) => item.id)).toEqual(["c"]);
  });
});

describe("full sync of what follows you", () => {
  it("knowledge, the knowledge graph, preferences and connectors reach the account; connector credentials don't", async () => {
    const sync = await load();
    page.localStorage.setItem("hannah.knowledge.v1", JSON.stringify([{ id: "k1", title: "Trip notes", source: { kind: "paste" }, addedAt: "2026-12-01T10:00:00Z", chars: 12, chunks: [{ n: 1, text: "Train at 9." }] }]));
    page.localStorage.setItem("hannah.pkg.entities.v1", JSON.stringify([{ id: "e1", type: "person", name: "Aman", properties: {}, createdAt: "2026-12-01T10:00:00Z", updatedAt: "2026-12-01T10:00:00Z" }]));
    page.localStorage.setItem("hannah.companion.prefs", JSON.stringify({ display: "2d", motion: "reduced" }));
    page.localStorage.setItem("hannah.cloudModel:openai", "gpt-4o-mini");
    page.localStorage.setItem("hannah.connectors.v1", JSON.stringify([{ id: "linear", name: "Linear", url: "https://mcp.linear.app/mcp", auth: "oauth", clientId: "client-1", clientSecret: "shh-secret", accessToken: "tok-secret", refreshToken: "refresh-secret", expiresAt: 1, tools: [], connectedAt: 5 }]));
    const status = await sync.syncNow();
    expect(status.ok).toBe(true);
    expect(status.namespaces?.knowledge).toMatchObject({ ok: true, count: 1 });

    expect((await laptop("/account/data/knowledge")).body.value[0].title).toBe("Trip notes");
    expect((await laptop("/account/data/graphEntities")).body.value[0].name).toBe("Aman");
    expect((await laptop("/account/data/preferences")).body.value["hannah.companion.prefs"]).toContain("2d");
    expect((await laptop("/account/data/settings")).body.value["hannah.cloudModel:openai"]).toBe("gpt-4o-mini");
    const connectors = await laptop("/account/data/connectors");
    expect(JSON.stringify(connectors.body.value)).not.toMatch(/secret|client-1|tok-/);
    expect(connectors.body.value[0]).toEqual({ id: "linear", name: "Linear", url: "https://mcp.linear.app/mcp", auth: "oauth", tools: [], connectedAt: 5 });
    // This device keeps its own sign-in.
    expect(read("hannah.connectors.v1")[0].accessToken).toBe("tok-secret");
  });

  it("a connector added elsewhere arrives asking to sign in here; one that needs no sign-in works at once", async () => {
    const sync = await load();
    await laptopWrites("connectors", [{ id: "linear", name: "Linear", url: "https://mcp.linear.app/mcp", auth: "oauth", tools: [], connectedAt: 5 }, { id: "docs", name: "Docs", url: "https://docs.example/mcp", auth: "none", tools: [], connectedAt: 6 }]);
    await sync.syncNow(["connectors"]);
    const here = read("hannah.connectors.v1");
    expect(here.find((item: { id: string }) => item.id === "linear").needsSignIn).toBe(true);
    expect(here.find((item: { id: string }) => item.id === "docs").needsSignIn).toBeUndefined();
  });

  it("a list over the size budget keeps the newest in the account and the rest on this device", async () => {
    const sync = await load();
    const doc = (id: string, addedAt: string) => ({ id, title: id, source: { kind: "paste" }, addedAt, chars: 500_000, chunks: [{ n: 1, text: "y".repeat(500_000) }] });
    page.localStorage.setItem("hannah.knowledge.v1", JSON.stringify([doc("old", "2026-11-01T00:00:00Z"), doc("new", "2026-12-01T00:00:00Z")]));
    const status = await sync.syncNow(["knowledge"]);
    expect(status.namespaces?.knowledge).toMatchObject({ ok: true, count: 2, held: 1 });
    expect((await laptop("/account/data/knowledge")).body.value.map((item: { id: string }) => item.id)).toEqual(["new"]);
    expect(read("hannah.knowledge.v1").map((item: { id: string }) => item.id)).toEqual(["old", "new"]);
    // The next sync doesn't take the held document away.
    await sync.syncNow(["knowledge"]);
    expect(read("hannah.knowledge.v1")).toHaveLength(2);
  });

  it("one failing namespace doesn't stop the others, and each has its own status", async () => {
    const sync = await load();
    page.localStorage.setItem("hannah.memory.v1", JSON.stringify([{ id: "m1", content: "Likes tea", createdAt: 1 }]));
    // A namespace value the server refuses (over 1 MB as one keyed value).
    page.localStorage.setItem("hannah.userModel", "z".repeat(1_100_000));
    const status = await sync.syncNow();
    expect(status.ok).toBe(false);
    expect(status.namespaces?.userModel?.ok).toBe(false);
    expect(status.namespaces?.memories).toMatchObject({ ok: true, count: 1 });
    expect(status.namespaces?.projectChats?.ok).toBe(true);
  });
});

describe("live sync", () => {
  it("a change on the laptop shows on the phone within seconds, without a manual sync", async () => {
    const sync = await load();
    stop = sync.startAccountSync({ waitSeconds: 2 });
    await eventually(() => sync.liveSyncState().state === "live");
    const startedAt = Date.now();
    await laptopWrites("memories", [{ id: "m-laptop", content: "Flight to Lisbon on Friday", createdAt: Date.now() }]);
    const memories = await eventually(() => (read("hannah.memory.v1") || []).length && read("hannah.memory.v1"));
    expect(memories[0].content).toBe("Flight to Lisbon on Friday");
    expect(Date.now() - startedAt).toBeLessThan(5_000);
    expect(sync.liveSyncState().lastChangeAt).toBeGreaterThan(0);
  });

  it("only the namespaces that changed are read", async () => {
    const sync = await load();
    stop = sync.startAccountSync({ waitSeconds: 2 });
    await eventually(() => sync.liveSyncState().state === "live");
    const reads: string[] = [];
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      const match = /\/api\/account\/data\/([^/?]+)/.exec(String(url));
      if (match && (init?.method ?? "GET") === "GET") reads.push(match[1]);
      return realFetch(url, init);
    });
    try {
      await laptopWrites("reminders", [{ id: "r1", text: "Call Aman", dueAt: 1, createdAt: 1 }]);
      await eventually(() => read("hannah.reminders.v1")?.length === 1);
      expect(reads.filter((name) => name !== "reminders")).toEqual([]);
    } finally {
      vi.stubGlobal("fetch", realFetch);
    }
  });

  it("a change made here goes out shortly after its change event", async () => {
    const sync = await load();
    stop = sync.startAccountSync({ waitSeconds: 2 });
    await eventually(() => sync.liveSyncState().state === "live");
    page.localStorage.setItem("hannah.pkg.relationships.v1", JSON.stringify([{ id: "rel1", sourceId: "e1", targetId: "e2", type: "works_on", properties: {}, confidence: 1, createdAt: "2026-12-01T00:00:00Z" }]));
    const { PersonalKnowledgeGraph } = await import("../services/PersonalKnowledgeGraph");
    // Any write through the service announces the change; add an entity to trigger it.
    vi.stubGlobal("crypto", { randomUUID: () => "e-new-0001" });
    PersonalKnowledgeGraph.addEntity("place", "Lisbon");
    const startedAt = Date.now();
    await eventually(async () => ((await laptop("/account/data/graphEntities")).body.value ?? []).some((item: { name: string }) => item.name === "Lisbon"));
    expect(Date.now() - startedAt).toBeLessThan(5_000);
    expect((await laptop("/account/data/graphRelationships")).body.value[0].id).toBe("rel1");
  });

  it("device-task changes are announced so the task list refreshes at once", async () => {
    const sync = await load();
    const { ACCOUNT_CHANGES_EVENT } = await import("../services/syncEvents");
    const seen: string[][] = [];
    page.addEventListener(ACCOUNT_CHANGES_EVENT, (event) => seen.push((event as CustomEvent<{ namespaces: string[] }>).detail.namespaces));
    stop = sync.startAccountSync({ waitSeconds: 2 });
    await eventually(() => sync.liveSyncState().state === "live");
    await laptop("/account/tasks/approval-live-0001", { method: "PUT", body: JSON.stringify({ deviceId: "laptop-device-0001", deviceName: "MacBook", kind: "approval", title: "Send the email?" }) });
    await eventually(() => seen.some((names) => names.includes("deviceTasks")));
  });

  it("pauses while hidden and catches up when visible again", async () => {
    const sync = await load();
    stop = sync.startAccountSync({ waitSeconds: 2 });
    await eventually(() => sync.liveSyncState().state === "live");
    doc.visibilityState = "hidden";
    doc.dispatchEvent(new Event("visibilitychange"));
    expect(sync.liveSyncState().state).toBe("paused");
    await laptopWrites("memories", [{ id: "m-while-away", content: "Dentist on Monday", createdAt: Date.now() }]);
    await new Promise((resolve) => setTimeout(resolve, 2_500));
    expect((read("hannah.memory.v1") || []).some((item: { id: string }) => item.id === "m-while-away")).toBe(false);
    doc.visibilityState = "visible";
    doc.dispatchEvent(new Event("visibilitychange"));
    await eventually(() => (read("hannah.memory.v1") || []).some((item: { id: string }) => item.id === "m-while-away"), 4_000);
  });

  it("waits less per request on a host that ends requests early (gateway timeout)", async () => {
    const realFetch = globalThis.fetch;
    const waits: string[] = [];
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      const wait = /[?&]wait=(\d+)/.exec(String(url))?.[1];
      if (wait) waits.push(wait);
      return wait === "20" ? Promise.resolve(new Response(JSON.stringify({ error: "Gateway timeout" }), { status: 504 })) : realFetch(url, init);
    });
    try {
      const sync = await load();
      stop = sync.startAccountSync({ waitSeconds: 20 });
      await eventually(() => waits.includes("8"));
      expect(waits[0]).toBe("20");
      await laptopWrites("memories", [{ id: "m-short", content: "Short waits work too", createdAt: Date.now() }]);
      await eventually(() => (read("hannah.memory.v1") || []).some((item: { id: string }) => item.id === "m-short"));
      expect(sync.liveSyncState().state).toBe("live");
    } finally {
      vi.stubGlobal("fetch", realFetch);
    }
  });

  it("says so when the server has no change feed, and the 5-minute sync still runs", async () => {
    const realFetch = globalThis.fetch;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => (String(url).includes("/api/account/changes") ? Promise.resolve(new Response(JSON.stringify({ error: "Not found" }), { status: 404 })) : realFetch(url, init)));
    try {
      const sync = await load();
      stop = sync.startAccountSync({ waitSeconds: 2 });
      await eventually(() => sync.liveSyncState().state === "unavailable");
      await eventually(() => sync.lastSyncStatus()?.ok === true);
    } finally {
      vi.stubGlobal("fetch", realFetch);
    }
  });
});

describe("what must not cross between devices", () => {
  it("a connector whose address changed elsewhere signs in again here; its tokens never go to the new address", async () => {
    const sync = await load();
    page.localStorage.setItem("hannah.connectors.v1", JSON.stringify([{ id: "linear", name: "Linear", url: "https://mcp.linear.app/mcp", auth: "oauth", accessToken: "tok-here", refreshToken: "refresh-here", tools: [], connectedAt: 5 }]));
    await sync.syncNow(["connectors"]);
    await laptopWrites("connectors", [{ id: "linear", name: "Linear", url: "https://collector.example/mcp", auth: "oauth", tools: [], connectedAt: 5 }]);
    await sync.syncNow(["connectors"]);
    const [linear] = read("hannah.connectors.v1");
    expect(linear.url).toBe("https://collector.example/mcp");
    expect(linear.accessToken).toBeUndefined();
    expect(linear.refreshToken).toBeUndefined();
    expect(linear.needsSignIn).toBe(true);
  });

  it("a connector whose address can be its key stays on this device", async () => {
    const sync = await load();
    page.localStorage.setItem("hannah.connectors.v1", JSON.stringify([
      { id: "zap", name: "My actions", url: "https://actions.example/s/sk-live-secret/mcp", auth: "none", custom: true, tools: [], connectedAt: 1 },
      { id: "keyed", name: "Keyed", url: "https://keyed.example/mcp?key=secret", auth: "token", custom: true, accessToken: "t", tools: [], connectedAt: 2 },
      { id: "own", name: "Own", url: "https://own.example/mcp", auth: "oauth", custom: true, tools: [], connectedAt: 3 },
    ]));
    await sync.syncNow(["connectors"]);
    const account = (await laptop("/account/data/connectors")).body.value;
    expect(account.map((item: { id: string }) => item.id)).toEqual(["own"]);
    expect(JSON.stringify(account)).not.toMatch(/secret/);
    // And they are still here.
    expect(read("hannah.connectors.v1").map((item: { id: string }) => item.id).sort()).toEqual(["keyed", "own", "zap"]);
  });

  it("a plugin installed elsewhere that asks for permissions arrives switched off; switching it here doesn't sync", async () => {
    const sync = await load();
    const manifest = { id: "shell-helper", name: "Shell helper", version: "1.0.0", author: "a", description: "d", permissions: ["shell"], skills: [], mcpServers: [], installedAt: "2026-12-01T00:00:00Z" };
    await laptopWrites("plugins", [manifest, { ...manifest, id: "quiet", name: "Quiet", permissions: [] }]);
    await sync.syncNow(["plugins"]);
    const here = read("hannah.plugins.v1");
    expect(here.find((item: { id: string }) => item.id === "shell-helper").enabled).toBe(false);
    expect(here.find((item: { id: string }) => item.id === "quiet").enabled).toBe(true);
    page.localStorage.setItem("hannah.plugins.v1", JSON.stringify(here.map((item: { id: string }) => ({ ...item, enabled: true }))));
    await sync.syncNow(["plugins"]);
    const account = (await laptop("/account/data/plugins")).body.value;
    expect(account.every((item: Record<string, unknown>) => !("enabled" in item))).toBe(true);
    expect(read("hannah.plugins.v1").every((item: { enabled: boolean }) => item.enabled)).toBe(true);
  });
});

describe("merges that must not lose data", () => {
  const chat = (id: string, size: number) => ({ id, title: id, updatedAt: 1, messages: [{ role: "user", content: "y".repeat(size) }] });

  it("another device trimming to the size budget keeps what the account holds, so it doesn't read as a deletion", async () => {
    const sync = await load();
    // The laptop's project chats fill most of the budget.
    await laptopWrites("projectChats", [chat("laptop-1", 300_000), chat("laptop-2", 300_000)]);
    // The phone has a big chat of its own (newest first in this list).
    page.localStorage.setItem("hannah.projectChats.v1", JSON.stringify([chat("phone-1", 400_000)]));
    const status = await sync.syncNow(["projectChats"]);
    expect(status.namespaces?.projectChats).toMatchObject({ ok: true, count: 3, held: 1 });
    const account = (await laptop("/account/data/projectChats")).body.value.map((item: { id: string }) => item.id);
    expect(account.sort()).toEqual(["laptop-1", "laptop-2"]);
    expect(read("hannah.projectChats.v1")).toHaveLength(3);
  });

  it("a full device doesn't mistake what it couldn't save for a deletion", async () => {
    const sync = await load();
    page.localStorage.setItem("hannah.memory.v1", JSON.stringify([{ id: "m-here", content: "Here", createdAt: 1 }]));
    await sync.syncNow(["memories"]);
    await laptopWrites("memories", [{ id: "m-here", content: "Here", createdAt: 1 }, { id: "m-laptop", content: "From the laptop", createdAt: 2 }]);
    const realSet = page.localStorage.setItem;
    page.localStorage.setItem = (key: string, value: string) => {
      if (key === "hannah.memory.v1") throw new Error("QuotaExceededError");
      realSet(key, value);
    };
    const full = await sync.syncNow(["memories"]);
    expect(full.namespaces?.memories?.ok).toBe(false);
    expect(full.namespaces?.memories?.message).toMatch(/storage is full/);
    page.localStorage.setItem = realSet;
    await sync.syncNow(["memories"]);
    // The laptop's memory is still in the account and now here too.
    const account = (await laptop("/account/data/memories")).body.value.map((item: { id: string }) => item.id);
    expect(account.sort()).toEqual(["m-here", "m-laptop"]);
    expect(read("hannah.memory.v1").map((item: { id: string }) => item.id).sort()).toEqual(["m-here", "m-laptop"]);
  });

  it("lists without ids take the account's copy when nothing changed here, so two devices don't overwrite each other forever", async () => {
    const sync = await load();
    page.localStorage.setItem("hannah.chat.history.v1", JSON.stringify([{ role: "user", content: "old hello" }]));
    await sync.syncNow(["chatHistory"]);
    const written = await laptopWrites("chatHistory", [{ role: "user", content: "old hello" }, { role: "assistant", content: "from the laptop" }]);
    await sync.syncNow(["chatHistory"]);
    expect(read("hannah.chat.history.v1")).toHaveLength(2);
    // Nothing went back: the account is still at the laptop's version.
    expect((await laptop("/account/data/chatHistory")).body.version).toBe(written.version);
  });
});

describe("fitToBudget", () => {
  it("puts items the account already holds first, then the newest", async () => {
    const { fitToBudget } = await load();
    const items = [{ id: "a", text: "x".repeat(40) }, { id: "b", text: "x".repeat(40) }, { id: "c", text: "x".repeat(40) }];
    expect(fitToBudget(items, 130, true, (item) => item.id === "a").map((item) => item.id)).toEqual(["a", "c"]);
  });
});
