import { beforeEach, describe, expect, it, vi } from "vitest";

type Call = { path: string; init: RequestInit };
const server = vi.hoisted(() => ({
  calls: [] as Call[],
  signedIn: true,
  registered: true,
  devices: [] as unknown[],
  requests: new Map<string, Record<string, unknown>>(),
  sent: [] as unknown[],
  syncOk: true,
  syncs: 0,
  syncArgs: [] as unknown[],
  /** Device ids another signed-in device of the account holds. */
  heldIds: new Set<string>(),
  /** The live change feed's state ("live", "unavailable" on an older server, ...). */
  feed: "live",
}));

vi.mock("../services/Account", () => {
  class AccountError extends Error {
    constructor(message: string, readonly status: number, readonly reason?: string) {
      super(message);
    }
  }
  return {
    AccountError,
    accountRequest: vi.fn(async (path: string, init: RequestInit = {}) => {
      server.calls.push({ path, init });
      const body = init.body ? JSON.parse(String(init.body)) : {};
      if (path.startsWith("/api/account/devices/") && init.method === "PUT") {
        if (server.heldIds.has(decodeURIComponent(path.split("/").pop()!))) throw new AccountError("Another signed-in device already uses this id.", 409, "device-id-in-use");
        server.registered = true;
        return { device: { id: path.split("/").pop(), name: "Harsh's Mac (Chrome)", kind: body.kind, platform: "web", appVersion: "1", capabilities: body.capabilities, signedIn: true, online: true, lastSeenAt: Date.now(), createdAt: Date.now(), current: true } };
      }
      if (path === "/api/account/devices") return { devices: server.devices };
      if (path.startsWith("/api/account/requests") && (!server.registered || server.heldIds.has(body.deviceId ?? new URL(path, "http://x").searchParams.get("deviceId")))) throw new AccountError("Register this device with your account first.", 409, "device-unregistered");
      if (path === "/api/account/requests" && init.method === "POST") {
        const request = { id: body.id, type: body.type, title: body.title || body.payload.instruction, detail: body.type, status: "pending", from: { id: body.deviceId, name: "Harsh's Mac" }, target: body.target, payload: { type: body.type, ...body.payload }, result: null, claimedBy: null, createdAt: Date.now(), updatedAt: Date.now(), expiresAt: Date.now() + 600_000 };
        server.requests.set(body.id, request);
        return { request, candidates: [{ id: "dev-phone-000000001", name: "Pixel 9", kind: "android", online: true }] };
      }
      if (path.startsWith("/api/account/requests?")) return { incoming: [], running: [], sent: server.sent };
      if (path.startsWith("/api/account/requests/")) {
        const id = decodeURIComponent(path.split("/")[4]);
        return { request: server.requests.get(id) };
      }
      return {};
    }),
  };
});
vi.mock("../services/api", () => ({
  ACCOUNT_EVENT: "hannah:account",
  isAccountSession: () => server.signedIn,
  getAccountHint: () => (server.signedIn ? { email: "harsh@example.com", displayName: "Harsh Tambade" } : null),
}));
vi.mock("../services/AccountSync", () => ({
  LIVE_SYNC_EVENT: "hannah:live-sync",
  liveSyncState: () => ({ state: server.feed }),
  syncNow: vi.fn(async (options?: unknown) => {
    server.syncs += 1;
    server.syncArgs.push(options);
    return { at: Date.now(), ok: server.syncOk, message: server.syncOk ? "Synced" : "Couldn't reach the HANNAH server." };
  }),
}));
vi.mock("@capacitor/core", () => ({ Capacitor: { getPlatform: () => "web", isNativePlatform: () => false } }));

import { Continuity, describeResult, findDevice, getContinuityTools, syncUntil, type DeviceRequest } from "../services/Continuity";
import { MyDevices, detectCapabilities, deviceKind, personalDeviceName, type AccountDevice } from "../services/MyDevices";
import { ChatHistory } from "../services/ChatHistory";

function memoryStorage() {
  const store = new Map<string, string>();
  return { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); }, removeItem: (key: string) => { store.delete(key); } };
}

const phone: AccountDevice = { id: "dev-phone-000000001", name: "Pixel 9", kind: "android", platform: "android", appVersion: "1.9.0", capabilities: ["camera", "phone_call", "sms"], signedIn: true, online: true, lastSeenAt: Date.now(), createdAt: Date.now(), current: false };
const laptop: AccountDevice = { ...phone, id: "dev-laptop-00000001", name: "Harsh's MacBook", kind: "desktop", platform: "electron", capabilities: ["computer_control", "files"] };

/** The account's change feed reporting that requests changed. */
function feedReports(...namespaces: string[]) {
  window.dispatchEvent(new CustomEvent("hannah:account-changes", { detail: { namespaces } }));
}

beforeEach(() => {
  const target = new EventTarget();
  vi.stubGlobal("window", { localStorage: memoryStorage(), dispatchEvent: (event: Event) => target.dispatchEvent(event), addEventListener: target.addEventListener.bind(target), removeEventListener: target.removeEventListener.bind(target) });
  server.calls = [];
  server.signedIn = true;
  server.registered = true;
  server.devices = [];
  server.requests = new Map();
  server.sent = [];
  server.syncOk = true;
  server.syncs = 0;
  server.syncArgs = [];
  server.heldIds = new Set();
  server.feed = "live";
  Continuity.reset();
  MyDevices.reset();
});

const env = { platform: "web", userAgent: "", desktopBridge: false, desktopFiles: false, hannahOS: false, webGpu: false };
const MAC_CHROME = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36";

describe("what a device says about itself", () => {
  it("claims only what it can really do", () => {
    expect(detectCapabilities({ ...env, platform: "android" })).toEqual(["camera", "phone_call", "sms"]);
    expect(detectCapabilities({ ...env, platform: "electron", desktopBridge: true, desktopFiles: true })).toEqual(["browser", "computer_control", "files"]);
    // The desktop app without its control bridge can't act on the computer.
    expect(detectCapabilities({ ...env, platform: "electron", desktopFiles: true })).toEqual(["browser", "files"]);
    expect(detectCapabilities({ ...env, platform: "electron", hannahOS: true })).toContain("computer_control");
    expect(detectCapabilities({ ...env, webGpu: true })).toEqual(["browser", "local_model"]);
    // The merged control bridge, user MCP servers, and phone control on the sideload build with its service on.
    expect(detectCapabilities({ ...env, platform: "electron", desktopControl: true, mcp: true })).toEqual(["browser", "computer_control", "mcp"]);
    expect(detectCapabilities({ ...env, platform: "electron", mcp: false })).toEqual(["browser"]);
    expect(detectCapabilities({ ...env, platform: "web", mcp: true, desktopControl: true })).toEqual(["browser"]);
    expect(detectCapabilities({ ...env, platform: "android", phoneControl: true })).toEqual(["camera", "phone_call", "phone_control", "sms"]);
    expect(detectCapabilities({ ...env, platform: "android", phoneControl: false })).not.toContain("phone_control");
    expect(deviceKind({ platform: "electron", hannahOS: true, desktopBridge: true })).toBe("os");
    expect(deviceKind({ platform: "ios", hannahOS: false, desktopBridge: false })).toBe("ios");
  });

  it("is named after its owner", () => {
    expect(personalDeviceName("Harsh Tambade", { ...env, platform: "electron", userAgent: MAC_CHROME })).toBe("Harsh's Mac");
    expect(personalDeviceName("Harsh", { ...env, userAgent: MAC_CHROME })).toBe("Harsh's Mac (Chrome)");
    expect(personalDeviceName("James", { ...env, platform: "ios", userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0)" })).toBe("James' iPhone");
    expect(personalDeviceName("", { ...env, platform: "android", userAgent: "Mozilla/5.0 (Linux; Android 15)" })).toBe("Android phone");
  });

  it("registers with its kind and capabilities, and adopts the name the account has for it", async () => {
    const device = await MyDevices.register();
    expect(device?.name).toBe("Harsh's Mac (Chrome)");
    const put = server.calls.find((call) => call.init.method === "PUT")!;
    expect(JSON.parse(String(put.init.body))).toMatchObject({ kind: "web", capabilities: expect.any(Array) });
    server.signedIn = false;
    expect(await MyDevices.register()).toBeNull();
  });
});

describe("requests between devices", () => {
  it("syncs the chat before handing it off, and sends the message it was at", async () => {
    const messages = [{ id: "m1", role: "user" as const, content: "Plan Lisbon" }, { id: "m2", role: "assistant" as const, content: "Here's a plan" }, { role: "system" as const, content: "Searching…" }];
    const { request } = await Continuity.handoffChat(phone.id, { chatId: "chat-1", projectId: null, messages, title: "Plan Lisbon" });
    expect(server.syncs).toBe(1);
    // syncNow queues a fresh run after one already going, which may have read the chat before its last message.
    expect(server.syncArgs).toEqual([undefined]);
    expect(request.payload).toMatchObject({ type: "handoff", view: "chat", chatId: "chat-1", lastMessageId: "m2" });
    const post = server.calls.find((call) => call.path === "/api/account/requests")!;
    expect(JSON.parse(String(post.init.body)).target).toEqual({ deviceId: phone.id });

    server.syncOk = false;
    await expect(Continuity.handoffChat(phone.id, { chatId: "chat-1", projectId: null, messages, title: "Plan Lisbon" })).rejects.toThrow(/couldn't sync first/);
  });

  it("registers this device before its first request, so the server never has to refuse it", async () => {
    server.registered = false;
    await Continuity.refresh();
    expect(server.calls.map((call) => `${call.init.method ?? "GET"} ${call.path.split("?")[0]}`)).toEqual(["PUT /api/account/devices/" + MyDevices.thisId(), "GET /api/account/requests"]);
    expect(Continuity.snapshot().error).toBe("");
  });

  it("registers again and retries when the server has forgotten this device", async () => {
    await MyDevices.register();
    server.calls = [];
    server.registered = false;
    await Continuity.sendToDevice(phone.id, { kind: "link", url: "https://example.com" });
    expect(server.calls.map((call) => call.init.method ?? "GET")).toEqual(["POST", "PUT", "POST"]);
  });

  it("takes a new id when another signed-in device holds this one, and retries with it", async () => {
    const old = MyDevices.thisId();
    server.heldIds.add(old);
    server.registered = false;
    await Continuity.sendToDevice(phone.id, { kind: "text", text: "Door code 4512" });
    const fresh = MyDevices.thisId();
    expect(fresh).not.toBe(old);
    const puts = server.calls.filter((call) => call.init.method === "PUT").map((call) => call.path.split("/").pop());
    expect(puts).toEqual([old, fresh]);
    const posts = server.calls.filter((call) => call.path === "/api/account/requests").map((call) => JSON.parse(String(call.init.body)).deviceId);
    expect(posts).toEqual([fresh]);
  });

  it("posts a watched request's outcome to the chat once, and nothing for others", async () => {
    const posted: string[] = [];
    Continuity.attachChat((message) => posted.push(message.content));
    const { request } = await Continuity.send({ type: "action", target: { capability: "phone_call" }, payload: { instruction: "Call Mum" }, watch: true });
    await Continuity.send({ type: "action", target: { capability: "sms" }, payload: { instruction: "Text Sam" } });
    const done = { ...request, status: "done", claimedBy: { id: phone.id, name: "Pixel 9" }, result: { detail: "The dialer opened with Mum. Tap Call on the phone." } };
    server.sent = [done, { ...done, id: "req-other" }];
    await Continuity.refresh();
    await Continuity.refresh();
    expect(posted).toEqual(["From Pixel 9, about “Call Mum”:\n\nThe dialer opened with Mum. Tap Call on the phone."]);
  });

  it("keeps an outcome in the chat history when the chat isn't open", async () => {
    const { request } = await Continuity.send({ type: "action", target: { capability: "computer_control" }, payload: { instruction: "Organise my Downloads folder" }, watch: true });
    server.sent = [{ ...request, status: "declined", claimedBy: { id: laptop.id, name: laptop.name }, result: { detail: "Declined on Harsh's MacBook." } }];
    await Continuity.refresh();
    expect(ChatHistory.load().map((message) => message.content)).toEqual(["You declined “Organise my Downloads folder” on Harsh's MacBook."]);
  });

  it("describes outcomes without claiming more than happened", () => {
    const base = { id: "r", type: "action", title: "Call Mum", detail: "action", from: { id: "a", name: "Mac" }, target: { deviceId: null, capability: "phone_call" }, payload: { type: "action", instruction: "Call Mum" }, result: null, createdAt: 0, updatedAt: 0, expiresAt: 0 } as unknown as DeviceRequest;
    expect(describeResult({ ...base, status: "expired", claimedBy: null })).toBe("Nobody picked up “Call Mum” in time, so it expired.");
    expect(describeResult({ ...base, status: "expired", claimedBy: { id: "p", name: "Pixel" } })).toBe("Pixel took “Call Mum” but never reported back.");
    expect(describeResult({ ...base, status: "failed", claimedBy: { id: "p", name: "Pixel" }, result: { detail: "No contact called Mum" } })).toBe("Pixel couldn't do “Call Mum”: No contact called Mum");
  });

  it("hands chat work to the chat once", () => {
    const request = { id: "r1", from: { id: "a", name: "Mac" } } as DeviceRequest;
    Continuity.queueForChat({ kind: "run", request, instruction: "Call Mum" });
    expect(Continuity.peekChatWork()).toMatchObject({ kind: "run" });
    expect(Continuity.takeChatWork()).toMatchObject({ instruction: "Call Mum" });
    expect(Continuity.takeChatWork()).toBeNull();
  });

  it("syncs again until the handed-off message has arrived", async () => {
    let arrivesAfter = 2;
    const found = await syncUntil("m9", () => server.syncs >= arrivesAfter, { wait: async () => {} });
    expect(found).toBe(true);
    expect(server.syncs).toBe(2);
    arrivesAfter = 99;
    expect(await syncUntil("m9", () => server.syncs >= arrivesAfter, { tries: 2, wait: async () => {} })).toBe(false);
  });
});

describe("the device_request tool", () => {
  it("is offered only when signed in with another device, and lists them", async () => {
    expect(getContinuityTools()).toEqual([]);
    server.devices = [{ ...laptop, id: MyDevices.thisId(), current: true }, phone];
    await MyDevices.refresh();
    const [tool] = getContinuityTools();
    expect(tool.name).toBe("device_request");
    expect(tool.description).toContain("Pixel 9 (android, online; can: camera, phone_call, sms)");
    expect(tool.description).not.toContain("Harsh's MacBook");
    server.signedIn = false;
    expect(getContinuityTools()).toEqual([]);
  });

  it("asks by capability and reports exactly what came back", async () => {
    server.devices = [phone];
    await MyDevices.refresh();
    const [tool] = getContinuityTools();
    vi.useFakeTimers();
    try {
      const pending = tool.execute({ instruction: "Call Mum", capability: "phone_call" });
      await vi.advanceTimersByTimeAsync(0);
      const id = [...server.requests.keys()][0];
      server.requests.set(id, { ...server.requests.get(id)!, status: "done", claimedBy: { id: phone.id, name: "Pixel 9" }, result: { detail: "The dialer opened with Mum (+44 7700 900123). Tap Call on the phone." } });
      const reads = server.calls.filter((call) => call.path.startsWith("/api/account/requests/")).length;
      // Nothing is read again until the change feed says requests changed.
      await vi.advanceTimersByTimeAsync(10_000);
      expect(server.calls.filter((call) => call.path.startsWith("/api/account/requests/")).length).toBe(reads);
      feedReports("deviceRequests");
      await vi.advanceTimersByTimeAsync(0);
      const result = await pending as { ok: boolean; status: string; message: string };
      expect(result).toMatchObject({ ok: true, status: "done" });
      expect(result.message).toContain("Tap Call on the phone");
      const post = server.calls.find((call) => call.path === "/api/account/requests")!;
      expect(JSON.parse(String(post.init.body))).toMatchObject({ type: "action", target: { capability: "phone_call" }, payload: { instruction: "Call Mum" } });
      // Answered inline: not posted to the chat a second time.
      server.sent = [server.requests.get(id)];
      const posted: string[] = [];
      Continuity.attachChat((message) => posted.push(message.content));
      await Continuity.refresh();
      expect(posted).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("doesn't post an outcome to the chat while the tool is still waiting to report it itself", async () => {
    server.devices = [phone];
    await MyDevices.refresh();
    const [tool] = getContinuityTools();
    const posted: string[] = [];
    Continuity.attachChat((message) => posted.push(message.content));
    vi.useFakeTimers();
    try {
      const pending = tool.execute({ instruction: "Call Mum", capability: "phone_call" });
      await vi.advanceTimersByTimeAsync(0);
      const id = [...server.requests.keys()][0];
      const done = { ...server.requests.get(id)!, status: "done", claimedBy: { id: phone.id, name: "Pixel 9" }, result: { detail: "Called." } };
      server.requests.set(id, done);
      // The background poll sees the outcome before the tool's next look.
      server.sent = [done];
      await Continuity.refresh();
      expect(posted).toEqual([]);
      feedReports("deviceRequests");
      await vi.advanceTimersByTimeAsync(0);
      expect(await pending).toMatchObject({ status: "done" });
      await Continuity.refresh();
      expect(posted).toEqual([]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("posts the outcome to the chat when it arrives after the tool stopped waiting", async () => {
    server.devices = [phone];
    await MyDevices.refresh();
    const [tool] = getContinuityTools();
    const posted: string[] = [];
    Continuity.attachChat((message) => posted.push(message.content));
    vi.useFakeTimers();
    try {
      const pending = tool.execute({ instruction: "Call Mum", capability: "phone_call" });
      await vi.advanceTimersByTimeAsync(26_000);
      expect(await pending).toMatchObject({ status: "pending" });
    } finally {
      vi.useRealTimers();
    }
    const id = [...server.requests.keys()][0];
    server.sent = [{ ...server.requests.get(id)!, status: "done", claimedBy: { id: phone.id, name: "Pixel 9" }, result: { detail: "Called." } }];
    await Continuity.refresh();
    await Continuity.refresh();
    expect(posted).toEqual(["From Pixel 9, about “Call Mum”:\n\nCalled."]);
  });

  it("says it's waiting, not done, when the other device hasn't answered", async () => {
    server.devices = [laptop];
    await MyDevices.refresh();
    const [tool] = getContinuityTools();
    vi.useFakeTimers();
    try {
      const pending = tool.execute({ instruction: "Organise my Downloads folder", device: "macbook" });
      await vi.advanceTimersByTimeAsync(26_000);
      const result = await pending as { ok: boolean; status: string; message: string };
      expect(result.status).toBe("pending");
      expect(result.message).toMatch(/Don't say it's done/);
      const post = server.calls.find((call) => call.path === "/api/account/requests")!;
      expect(JSON.parse(String(post.init.body)).target).toEqual({ deviceId: laptop.id });
    } finally {
      vi.useRealTimers();
    }
    expect(await getContinuityTools()[0].execute({ instruction: "Call Mum", device: "toaster" })).toMatchObject({ ok: false });
  });

  it("waits on the change feed, ignores other namespaces, and stops when the feed says nothing changed", async () => {
    server.devices = [phone];
    await MyDevices.refresh();
    const [tool] = getContinuityTools();
    vi.useFakeTimers();
    try {
      const pending = tool.execute({ instruction: "Call Mum", capability: "phone_call" });
      await vi.advanceTimersByTimeAsync(0);
      const reads = () => server.calls.filter((call) => call.path.startsWith("/api/account/requests/")).length;
      expect(reads()).toBe(1);
      feedReports("chats", "memories");
      await vi.advanceTimersByTimeAsync(0);
      expect(reads()).toBe(1);
      await vi.advanceTimersByTimeAsync(26_000);
      expect(await pending).toMatchObject({ status: "pending" });
      expect(reads()).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("falls back to a slow read when the server has no change feed", async () => {
    let now = 0;
    let reads = 0;
    const waits: number[] = [];
    vi.spyOn(Date, "now").mockImplementation(() => now);
    vi.spyOn(Continuity, "get").mockImplementation(async () => {
      reads += 1;
      return { status: reads >= 3 ? "done" : "pending" } as DeviceRequest;
    });
    try {
      const watch = () => ({ next: async (ms: number) => { waits.push(ms); now += ms; return false; }, stop: () => {} });
      const done = await Continuity.waitFor("req-1", { timeoutMs: 150_000, watch, live: () => false });
      expect(done?.status).toBe("done");
      // One read at the start, then one a minute: not every 2 seconds.
      expect(waits).toEqual([60_000, 60_000]);
      expect(reads).toBe(3);
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("finds a device by name or by what people call it", () => {
    expect(findDevice([phone, laptop], "pixel")?.id).toBe(phone.id);
    expect(findDevice([phone, laptop], "my phone")?.id).toBe(phone.id);
    expect(findDevice([phone, laptop], "the laptop")?.id).toBe(laptop.id);
    expect(findDevice([phone, laptop], "fridge")).toBeNull();
  });
});
