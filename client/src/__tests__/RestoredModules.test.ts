import { beforeEach, describe, expect, it, vi } from "vitest";

// The modules that were placeholders, now working: each test checks the real behavior.
vi.mock("@capacitor/core", () => ({ Capacitor: { isNativePlatform: () => false, getPlatform: () => "web", isPluginAvailable: () => false }, registerPlugin: () => ({}) }));

const storage = () => { const store = new Map<string, string>(); return { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); }, removeItem: (key: string) => { store.delete(key); }, clear: () => store.clear() }; };
const stubWindow = () => vi.stubGlobal("window", Object.assign(new EventTarget(), { localStorage: storage(), sessionStorage: storage(), location: { origin: "https://app.example", href: "https://app.example/" } }));
stubWindow();

const { AgentOrchestrator } = await import("../services/AgentOrchestrator");
const { checkServer } = await import("../services/AgentNativeHomeService");
const { PAPAdapter } = await import("../services/PAPAdapter");
const { AgentInteropService } = await import("../services/AgentInteropService");
const { WebSocketHardwareAdapter, checkDeviceAddress } = await import("../services/HardwareAdapter");
const { ResearchAgent, FreelanceAgent, RouterAgent, defaultAgentProfiles } = await import("../services/AgentRouter");
const { ChaosEngine } = await import("../services/ChaosEngine");
const { MemoryService } = await import("../services/MemoryService");
const { selectMemoriesForPrompt } = await import("../services/MemoryStore");

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

beforeEach(stubWindow);

describe("orchestration runs real agent turns", () => {
  it("each step's answer comes from the model, with what earlier steps found; reviewers' points reach the synthesis", async () => {
    const prompts: string[] = [];
    const ask = async (prompt: string) => {
      prompts.push(prompt);
      if (prompt.startsWith("You are a skeptical reviewer")) return '{"points": ["The price is from 2023"]}';
      if (prompt.startsWith("You are a devil's advocate")) return '{"points": []}';
      if (prompt.startsWith("Write the final answer")) return "Final: compare prices; note the 2023 figure may be outdated.";
      return `answer for: ${/Your step: (.*)/.exec(prompt)?.[1]}`;
    };
    const result = await AgentOrchestrator.orchestrate("research and compare electric scooters", { ask });
    const steps = prompts.filter((prompt) => prompt.startsWith("You are HANNAH's"));
    expect(steps.length).toBe(result.dag.nodes.length);
    expect(result.dag.nodes.every((node) => node.status === "completed")).toBe(true);
    if (result.dag.nodes.some((node) => node.dependencies.length)) expect(steps.some((prompt) => prompt.includes("What earlier steps found"))).toBe(true);
    expect(result.reviews[0].skepticFeedback).toBe("The price is from 2023");
    expect(result.finalResponse).toMatch(/2023 figure/);
    expect(result.reviews[0].confidence).toBeLessThan(0.95);
  });
});

describe("the home server is checked, not imagined", () => {
  it("reports a healthy server with what it offers, and an unreachable one with the reason", async () => {
    const healthy = await checkServer("https://hannah.example", async (url) => (String(url).endsWith("/api/health") ? json({ status: "ok", ready: true, provider: "Groq" }) : json({ accounts: { enabled: false }, database: { ready: false }, vault: false })));
    expect(healthy).toMatchObject({ ready: true, provider: "Groq", accounts: false, database: false });
    expect(healthy.error).toBeUndefined();
    const down = await checkServer("https://down.example", async () => { throw new TypeError("fetch failed"); });
    expect(down.error).toMatch(/fetch failed/);
  });
});

describe("PAP sign-in is real OAuth with PKCE", () => {
  const profile = { name: "Shop", client_id: "hannah-app", actions_endpoint: "https://shop.example/pap/actions", oauth: { authorization_endpoint: "https://shop.example/oauth/authorize", token_endpoint: "https://shop.example/oauth/token" } };
  it("sends a S256 challenge, exchanges the code with the matching verifier, rejects a foreign state, and acts only when confirmed", async () => {
    const calls: Array<{ url: string; init?: RequestInit }> = [];
    const fetchImpl = (async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      if (url.endsWith("/.well-known/pap.json")) return json(profile);
      if (url.endsWith("/oauth/token")) return json({ access_token: "at-123", expires_in: 3600 });
      if (url.endsWith("/pap/actions")) return json({ orderId: "o1" });
      return new Response("", { status: 404 });
    }) as typeof fetch;
    const { url, state } = await PAPAdapter.beginAuth("shop.example", ["orders"], { fetchImpl });
    const authorize = new URL(url);
    expect(authorize.searchParams.get("code_challenge_method")).toBe("S256");
    expect(authorize.searchParams.get("client_id")).toBe("hannah-app");
    await expect(PAPAdapter.completeAuth("shop.example", "code-1", "not-the-state", ["orders"], { fetchImpl })).rejects.toThrow(/wasn't started here/);
    const session = await PAPAdapter.completeAuth("shop.example", "code-1", state, ["orders"], { fetchImpl });
    expect(session.accessToken).toBe("at-123");
    const exchange = new URLSearchParams(String(calls.find((call) => call.url.endsWith("/oauth/token"))!.init!.body));
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(exchange.get("code_verifier")!)));
    expect(btoa(String.fromCharCode(...digest)).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "")).toBe(authorize.searchParams.get("code_challenge"));
    expect(await PAPAdapter.execute("shop.example", "order", { item: "tea" }, { fetchImpl })).toMatchObject({ status: "pending_user_confirmation" });
    expect(calls.some((call) => call.url.endsWith("/pap/actions"))).toBe(false);
    const done = await PAPAdapter.execute("shop.example", "order", { item: "tea" }, { confirmed: true, fetchImpl });
    expect(done).toMatchObject({ status: "done", result: { orderId: "o1" } });
    expect((calls.find((call) => call.url.endsWith("/pap/actions"))!.init!.headers as Record<string, string>).Authorization).toBe("Bearer at-123");
  });
});

describe("the agent card is the real one", () => {
  it("lists the device's actual tools and the server's A2A endpoint", async () => {
    const card = await AgentInteropService.expose({ tools: [{ name: "calendar_events" }, { name: "phone_call", requiresApproval: true }], fetchImpl: (async () => json({ name: "HANNAH", url: "https://hannah.example/api/a2a", skills: [{ id: "chat", name: "Chat" }] })) as typeof fetch });
    expect(card).toMatchObject({ source: "server", url: "https://hannah.example/api/a2a", skills: [{ id: "chat", name: "Chat" }] });
    expect(card.capabilities).toEqual(["chat", "memory", "calendar_events", "phone_call"]);
    const offline = await AgentInteropService.expose({ tools: [], fetchImpl: (async () => { throw new Error("offline"); }) as typeof fetch });
    expect(offline.source).toBe("device-only");
  });
});

describe("hardware pairs and commands only with the device's own answer", () => {
  function fakeDevice(reply: (message: Record<string, unknown>) => Record<string, unknown> | null) {
    const sent: Array<Record<string, unknown>> = [];
    const socket = {
      readyState: 0, onopen: null as ((event: unknown) => void) | null, onmessage: null as ((event: { data: unknown }) => void) | null, onerror: null as ((event: unknown) => void) | null, onclose: null as ((event: unknown) => void) | null,
      send(data: string) { const message = JSON.parse(data); sent.push(message); const answer = reply(message); if (answer) setTimeout(() => socket.onmessage?.({ data: JSON.stringify(answer) }), 1); },
      close() { socket.readyState = 3; },
    };
    const factory = () => { setTimeout(() => { socket.readyState = 1; socket.onopen?.({}); }, 1); return socket; };
    return { factory, sent };
  }

  it("pairs when the device welcomes the pairing code, sends commands that are acknowledged, and refuses unsafe addresses", async () => {
    const device = fakeDevice((message) => message.type === "hello" ? (message.pairingCode === "4821" ? { type: "welcome", deviceId: "esp32-1", name: "Desk speaker", modalities: ["audio", "expression"], battery: 77 } : { type: "refused", reason: "wrong pairing code" }) : message.type === "command" ? { type: "ack", id: message.id, status: "ok" } : null);
    const adapter = new WebSocketHardwareAdapter(device.factory, 500);
    await expect(adapter.pair("ws://speaker.local:8765#0000")).rejects.toThrow(/refused pairing/);
    await adapter.pair("ws://speaker.local:8765#4821");
    expect(adapter.isPaired()).toBe(true);
    expect(await adapter.getHealth()).toMatchObject({ battery: 77, connected: true });
    expect(await adapter.sendCommand({ type: "audio", payload: { say: "hi" } })).toEqual({ status: "acknowledged" });
    await expect(adapter.sendCommand({ type: "vision", payload: {} })).rejects.toThrow(/doesn't support vision/);
    expect(() => checkDeviceAddress("ws://203.0.113.9:8765")).toThrow(/wss:\/\//);
    expect(checkDeviceAddress("wss://203.0.113.9:8765#77")).toMatchObject({ pairingCode: "77" });
  });

  it("a command the device never confirms fails instead of claiming it was sent", async () => {
    const device = fakeDevice((message) => (message.type === "hello" ? { type: "welcome", deviceId: "d", name: "Lamp", modalities: [] } : null));
    const adapter = new WebSocketHardwareAdapter(device.factory, 50);
    await adapter.pair("ws://lamp.local");
    await expect(adapter.sendCommand({ type: "expression", payload: {} })).rejects.toThrow(/didn't confirm/);
  });

  it("a late close from the previous device doesn't drop the one paired after it", async () => {
    const sockets: Array<{ onclose: ((event: unknown) => void) | null }> = [];
    const first = fakeDevice((message) => (message.type === "hello" ? { type: "welcome", deviceId: "a", name: "Old", modalities: [] } : null));
    const second = fakeDevice((message) => (message.type === "hello" ? { type: "welcome", deviceId: "b", name: "New", modalities: [] } : message.type === "command" ? { type: "ack", id: message.id, status: "ok" } : null));
    let next = first.factory;
    const adapter = new WebSocketHardwareAdapter((url) => { const socket = next(); sockets.push(socket as never); return socket as never; }, 500);
    await adapter.pair("ws://old.local");
    next = second.factory;
    await adapter.pair("ws://new.local");
    // The browser delivers the old socket's close event after the new device is paired.
    sockets[0].onclose?.({});
    expect(adapter.isPaired()).toBe(true);
    expect(await adapter.sendCommand({ type: "audio", payload: {} })).toEqual({ status: "acknowledged" });
  });
});

describe("delegated agents do real work", () => {
  it("research runs a web worker per part of the question and combines them with sources; a quick answer is one model turn", async () => {
    const turns: Array<{ prompt: string; tools: string }> = [];
    const turn = async (input: { prompt: string; tools: "none" | "web" }) => {
      turns.push(input);
      if (input.tools === "web") return /Ather/.test(input.prompt) ? "Ather 450X costs ₹1.5 lakh (https://ather.example/450x)." : "Ola S1 costs ₹1.2 lakh (https://ola.example/s1).";
      if (/research notes/.test(input.prompt)) return "Ola is cheaper; Ather costs more (sources: ather.example, ola.example).";
      return "Hello!";
    };
    const research = new RouterAgent(defaultAgentProfiles).delegate("research", undefined, turn) as InstanceType<typeof ResearchAgent>;
    const result = await research.run("Ather 450X vs Ola S1");
    expect(turns.filter((item) => item.tools === "web")).toHaveLength(2);
    expect(result.reply).toMatch(/Ola is cheaper/);
    expect(result.sources).toEqual(["https://ather.example/450x", "https://ola.example/s1"]);
    const quick = new FreelanceAgent(defaultAgentProfiles.chat ?? defaultAgentProfiles.default, turn);
    expect((await quick.run("hi")).reply).toBe("Hello!");
  });
});

describe("memories are checked again before they reach the model", () => {
  it("chaos mode's corrupted-memory fault sends none; normally they go", () => {
    MemoryService.remember("My dog Bruno is a beagle", { source: { kind: "you" } });
    expect(selectMemoriesForPrompt("what breed is bruno").texts).toEqual(["My dog Bruno is a beagle"]);
    vi.spyOn(ChaosEngine, "consume").mockImplementation((fault) => fault === "corrupted-memory");
    expect(selectMemoriesForPrompt("what breed is bruno").texts).toEqual([]);
    vi.restoreAllMocks();
  });
});
