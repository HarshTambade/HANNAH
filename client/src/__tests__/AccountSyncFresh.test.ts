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
  it("a call while a run is going waits for a run after it, which reads this device's data again", async () => {
    let release!: () => void;
    account.gate = new Promise((resolve) => { release = resolve; });
    const first = syncNow();
    const second = syncNow();
    const third = syncNow();
    await Promise.resolve();
    release();
    expect((await first).ok).toBe(true);
    // Calls during the run share one queued run, which starts after the first ends.
    expect(await second).toBe(await third);
    expect((await second).ok).toBe(true);
    expect(account.reads.length).toBe(SYNC_NAMESPACES.length * 2);
  });
});
