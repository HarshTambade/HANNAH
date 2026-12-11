import { beforeEach, describe, expect, it, vi } from "vitest";

// A run that started before the newest change must not stand in for a sync
// made after it (a chat handed off right after its last message was saved).
const account = vi.hoisted(() => ({ reads: [] as string[], gate: null as null | Promise<void> }));

vi.mock("../services/Account", () => ({
  AccountError: class extends Error {},
  Account: {
    readData: vi.fn(async (name: string) => {
      account.reads.push(name);
      if (account.gate) await account.gate;
      return { value: name === "settings" ? {} : [], version: 1 };
    }),
    writeData: vi.fn(async () => ({ version: 2 })),
  },
}));
vi.mock("../services/api", () => ({ isAccountSession: () => true }));
vi.mock("../services/Diagnostics", () => ({ Diagnostics: { log: () => undefined } }));

import { SYNC_NAMESPACES, syncNow } from "../services/AccountSync";

function memoryStorage() {
  const store = new Map<string, string>();
  return { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); }, removeItem: (key: string) => { store.delete(key); } };
}

beforeEach(() => {
  vi.stubGlobal("window", { localStorage: memoryStorage(), dispatchEvent: () => true });
  account.reads = [];
  account.gate = null;
});

describe("syncNow", () => {
  it("shares a run already going, unless asked for a fresh one", async () => {
    let release!: () => void;
    account.gate = new Promise((resolve) => { release = resolve; });
    const first = syncNow();
    const shared = syncNow();
    const fresh = syncNow({ fresh: true });
    await Promise.resolve();
    release();
    expect((await first).ok).toBe(true);
    expect(await shared).toBe(await first);
    expect((await fresh).ok).toBe(true);
    // The shared call read nothing of its own; the fresh one read every namespace again after the first run ended.
    expect(account.reads.length).toBe(SYNC_NAMESPACES.length * 2);
  });
});
