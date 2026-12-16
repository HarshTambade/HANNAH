import { beforeEach, describe, expect, it, vi } from "vitest";
import type { DecisionAnswer, PilotEngine, PilotObservation, PilotRun } from "../services/pilot/protocol";
import type { LiveGrant, LiveSessionDeps, LiveSocket } from "../services/pilot/live";

vi.mock("../services/api", () => ({ apiFetch: vi.fn(), apiUrl: (path: string) => path }));

const { LiveSession, filterActLines, coordinatesIn, matchElements, openaiCodec, geminiCodec, toPcm16 } = await import("../services/pilot/live");
const { PILOT_VOICE_KEYS } = await import("../services/pilot/voice");

function memoryStorage() {
  const store = new Map<string, string>();
  return { getItem: (key: string) => store.get(key) ?? null, setItem: (key: string, value: string) => { store.set(key, value); }, removeItem: (key: string) => { store.delete(key); }, clear: () => store.clear() };
}

class FakeSocket implements LiveSocket {
  readyState = 0;
  sent: unknown[] = [];
  closed = false;
  onopen: ((event: unknown) => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code?: number }) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  constructor(readonly url: string, readonly protocols: string[]) {}
  send(data: string) { this.sent.push(JSON.parse(data)); }
  close() { this.closed = true; }
  open() { this.readyState = 1; this.onopen?.({}); }
  receive(payload: unknown) { this.onmessage?.({ data: JSON.stringify(payload) }); }
  drop() { this.readyState = 3; this.onclose?.({ code: 1006 }); }
}

function fakeRun(partial: Partial<PilotRun> = {}): PilotRun {
  return { id: "r1", request: "", mode: "background", state: "done", startedAt: 0, finishedAt: 1, steps: [], summary: null, error: null, sharing: null, ...partial };
}

function fakeEngine() {
  return {
    run: vi.fn(async (text: string) => fakeRun({ request: text, summary: "Task finished." })),
    act: vi.fn(async (lines: string[]) => fakeRun({ steps: lines.map((line) => ({ line, outcome: "ran" as const, at: 0 })) })),
    decide: vi.fn(async () => [{ kind: "done", answer: true, confidence: 0.8, via: "model" }] as DecisionAnswer[]),
    stop: vi.fn(), mode: () => "background" as const, setMode: vi.fn(), current: () => null, runs: () => [], timings: () => [], subscribe: () => () => undefined,
  } satisfies PilotEngine;
}

const observation: PilotObservation = {
  observationId: "o1", observedAt: 0, app: { name: "Mail", bundleId: "mail" }, window: null, windows: [], focused: null, dialogs: [], errors: [], text: "", truncated: false,
  elements: [
    { path: "a", role: "AXTextField", label: "To" },
    { path: "b", role: "AXButton", label: "Send", frame: { x: 100, y: 200, width: 60, height: 30 } },
    { path: "c", role: "AXTextField", label: "Password", value: "hunter2", secure: true, frame: { x: 0, y: 0, width: 10, height: 10 } },
  ],
};

const openaiGrant: LiveGrant = { provider: "openai", model: "gpt-realtime-2.1", url: "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1", clientSecret: "ek_123", expiresAt: 0, audioRate: 24000 };
const geminiGrant: LiveGrant = { provider: "gemini", model: "gemini-4-live", url: "wss://generativelanguage.googleapis.com/ws/x.BidiGenerateContentConstrained", token: "auth_tokens/t", expiresAt: 0, audioRate: 16000, setup: { model: "models/gemini-4-live" } };

function harness(overrides: Partial<LiveSessionDeps> = {}, grant = openaiGrant) {
  const engine = fakeEngine();
  const sockets: FakeSocket[] = [];
  const timers: Array<{ fn: () => void; ms: number; cleared?: boolean }> = [];
  const micStop = vi.fn();
  const micRates: number[] = [];
  let micChunk: ((chunk: { pcm16: Int16Array; level: number }) => void) | null = null;
  const fetchSession = vi.fn(async () => grant);
  const session = new LiveSession({
    engine: () => engine,
    fetchSession,
    createSocket: (url, protocols) => { const socket = new FakeSocket(url, protocols); sockets.push(socket); return socket; },
    microphone: async (rate, onChunk) => { micRates.push(rate); micChunk = onChunk; return micStop; },
    frameSource: async () => ({ base64: "AAAA", mediaType: "image/jpeg", width: 10, height: 10, capturedAt: 0, changed: true }),
    observe: async () => observation,
    settings: () => ({ stt: "hannah", whisperUrl: "", language: "", speakReplies: false, liveProvider: grant.provider }),
    setTimer: (fn, ms) => { const timer = { fn, ms }; timers.push(timer); return timer; },
    clearTimer: (handle) => { (handle as { cleared?: boolean }).cleared = true; },
    now: () => 10_000,
    ...overrides,
  });
  return { session, engine, sockets, timers, micStop, micRates, fetchSession, chunk: (level: number) => micChunk?.({ pcm16: new Int16Array([1, 2]), level }) };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

async function toolCall(socket: FakeSocket, name: string, args: unknown, callId = "c1") {
  socket.receive({ type: "response.output_item.done", item: { type: "function_call", status: "completed", call_id: callId, name, arguments: JSON.stringify(args) } });
  for (let index = 0; index < 5; index += 1) await flush();
  const outputs = socket.sent.filter((item) => (item as { item?: { type?: string } }).item?.type === "function_call_output") as Array<{ item: { call_id: string; output: string } }>;
  const output = outputs.find((item) => item.item.call_id === callId);
  return output ? JSON.parse(output.item.output) as Record<string, unknown> : null;
}

beforeEach(() => {
  vi.stubGlobal("localStorage", memoryStorage());
});

describe("coordinate filter", () => {
  const boxes = [{ x: 100, y: 200, width: 60, height: 30 }];
  it("reads the raw points of pointing commands only", () => {
    expect(coordinatesIn("click 10 20 left x2")).toEqual([{ x: 10, y: 20 }]);
    expect(coordinatesIn("drag 1 2 3 4")).toEqual([{ x: 1, y: 2 }, { x: 3, y: 4 }]);
    expect(coordinatesIn("press #3")).toEqual([]);
    expect(coordinatesIn("type \"10 20\"")).toEqual([]);
    expect(coordinatesIn("wait 500")).toEqual([]);
  });
  it("allows coordinates within 48 px of a found box and refuses others", () => {
    const { allowed, refused } = filterActLines(["click 130 215", "click 200 215", "click 210 215", "press #2", "scroll 900 900 0 -3", "drag 120 210 500 500"], boxes);
    expect(allowed).toEqual(["click 130 215", "click 200 215", "press #2"]);
    expect(refused.map((item) => item.line)).toEqual(["click 210 215", "scroll 900 900 0 -3", "drag 120 210 500 500"]);
  });
  it("refuses every raw coordinate before anything was found", () => {
    expect(filterActLines(["click 1 1"], []).allowed).toEqual([]);
  });
});

describe("find matching", () => {
  it("numbers elements as #N (1-based) and never returns a password value", () => {
    const found = matchElements(observation, "the Send button");
    expect(found[0]).toMatchObject({ element: 2, label: "Send", box: { x: 100, y: 200, width: 60, height: 30 } });
    const secret = matchElements(observation, "password");
    expect(JSON.stringify(secret)).not.toContain("hunter2");
  });
});

describe("codecs", () => {
  it("OpenAI: ephemeral key as subprotocol, frames as images with old ones deleted", () => {
    const codec = openaiCodec(openaiGrant, 2);
    expect(codec.protocols()).toEqual(["realtime", "openai-insecure-api-key.ek_123"]);
    const sent = [1, 2, 3].flatMap(() => codec.frame({ base64: "x", mediaType: "image/jpeg" })).map((item) => JSON.parse(item));
    expect(sent.filter((item) => item.type === "conversation.item.delete")).toHaveLength(1);
  });
  it("Gemini: token in the URL, setup first, tool calls and responses", () => {
    const codec = geminiCodec(geminiGrant);
    expect(codec.url()).toBe("wss://generativelanguage.googleapis.com/ws/x.BidiGenerateContentConstrained?access_token=auth_tokens%2Ft");
    expect(JSON.parse(codec.open()[0])).toEqual({ setup: { model: "models/gemini-4-live" } });
    expect(codec.ready()).toBe(false);
    expect(codec.decode(JSON.stringify({ setupComplete: {} }))).toEqual([{ type: "ready" }]);
    expect(codec.ready()).toBe(true);
    expect(codec.decode(JSON.stringify({ toolCall: { functionCalls: [{ id: "f1", name: "find", args: { description: "Send" } }] } }))).toEqual([{ type: "tool-call", callId: "f1", name: "find", args: { description: "Send" } }]);
    expect(JSON.parse(codec.toolResult("f1", "find", { ok: true })[0])).toEqual({ toolResponse: { functionResponses: [{ id: "f1", name: "find", response: { ok: true } }] } });
    expect(JSON.parse(codec.audio("AA==")[0]).realtimeInput.audio.mimeType).toBe("audio/pcm;rate=16000");
  });
  it("resamples float audio to PCM16", () => {
    const pcm = toPcm16(new Float32Array([0, 1, -1, 0.5, 0, 0]), 48000, 24000);
    expect(Array.from(pcm)).toEqual([0, -32768, 0]);
  });
});

describe("LiveSession", () => {
  it("connects, opens the mic at the provider's rate, streams audio and frames", async () => {
    const h = harness();
    await h.session.connect("openai");
    const socket = h.sockets[0];
    expect(socket.url).toBe(openaiGrant.url);
    socket.open();
    await flush();
    expect(h.micRates).toEqual([24000]);
    expect(h.session.current().state).toBe("listening");
    expect(h.session.current().message).toMatch(/voice and screen to OpenAI/);
    h.chunk(0.5);
    expect(socket.sent.some((item) => (item as { type: string }).type === "input_audio_buffer.append")).toBe(true);
    // The first frame goes out right away.
    h.timers.find((timer) => timer.ms === 0)?.fn();
    await flush();
    expect(socket.sent.some((item) => JSON.stringify(item).includes("input_image"))).toBe(true);
    // A duplicate ready event doesn't open a second microphone.
    socket.receive({ type: "session.created" });
    await flush();
    expect(h.micRates).toHaveLength(1);
  });

  it("dispatches act, find, check, say and task", async () => {
    const h = harness();
    const said: string[] = [];
    h.session.onSay((text) => said.push(text));
    await h.session.connect("openai");
    const socket = h.sockets[0];
    socket.open();
    await flush();

    const found = await toolCall(socket, "find", { description: "Send button" }, "f");
    expect(found).toMatchObject({ ok: true, app: "Mail" });
    expect((found?.elements as Array<{ ref: string }>)[0].ref).toBe("#2");

    const acted = await toolCall(socket, "act", { lines: ["press #2", "click 130 215", "click 900 900"] }, "a");
    expect(h.engine.act).toHaveBeenCalledWith(["press #2", "click 130 215"]);
    expect((acted?.refused as Array<{ line: string }>).map((item) => item.line)).toEqual(["click 900 900"]);

    const checked = await toolCall(socket, "check", { question: "Is the mail sent?" }, "k");
    expect(h.engine.decide).toHaveBeenCalledWith([{ kind: "done", goal: "Is the mail sent?" }]);
    expect(checked).toMatchObject({ ok: true, answer: true });

    await toolCall(socket, "say", { text: "Sending it now." }, "s");
    expect(said).toContain("Sending it now.");

    const task = await toolCall(socket, "task", { text: "file every invoice" }, "t");
    expect(task).toMatchObject({ ok: true, started: true });
    expect(h.engine.run).toHaveBeenCalledWith("file every invoice");
    await flush();
    expect(socket.sent.some((item) => JSON.stringify(item).includes("Task done: Task finished."))).toBe(true);

    const unknown = await toolCall(socket, "rm", {}, "u");
    expect(unknown).toMatchObject({ ok: false });
  });

  it("act with only far-away coordinates runs nothing", async () => {
    const h = harness();
    await h.session.connect("openai");
    h.sockets[0].open();
    await flush();
    const result = await toolCall(h.sockets[0], "act", { lines: ["click 5 5"] });
    expect(result).toMatchObject({ ok: false });
    expect(h.engine.act).not.toHaveBeenCalled();
  });

  it("stop disconnects at once and closes the microphone; Esc twice also stops the engine", async () => {
    let escape: (() => void) | null = null;
    const h = harness({ onStopSignal: (listener) => { escape = listener; return () => { escape = null; }; } });
    await h.session.connect("openai");
    const socket = h.sockets[0];
    socket.open();
    await flush();
    h.session.stop();
    expect(socket.closed).toBe(true);
    expect(h.micStop).toHaveBeenCalled();
    expect(h.session.current().state).toBe("off");
    expect(h.engine.stop).not.toHaveBeenCalled();
    expect(escape).toBeNull();

    await h.session.connect("openai");
    h.sockets[1].open();
    await flush();
    (escape as unknown as () => void)();
    expect(h.sockets[1].closed).toBe(true);
    expect(h.engine.stop).toHaveBeenCalledWith("Esc twice");
    // Nothing is sent after stopping.
    const before = h.sockets[1].sent.length;
    h.chunk(0.5);
    expect(h.sockets[1].sent.length).toBe(before);
  });

  it("reconnects with backoff and a fresh token when the socket drops", async () => {
    const h = harness();
    await h.session.connect("openai");
    h.sockets[0].open();
    await flush();
    h.sockets[0].drop();
    expect(h.micStop).toHaveBeenCalled();
    expect(h.session.current().state).toBe("reconnecting");
    const retry = h.timers.find((timer) => timer.ms === 500);
    expect(retry).toBeDefined();
    retry?.fn();
    await flush();
    expect(h.fetchSession).toHaveBeenCalledTimes(2);
    expect(h.sockets).toHaveLength(2);
    h.sockets[1].drop();
    expect(h.timers.some((timer) => timer.ms === 1000)).toBe(true);
  });

  it("does not reconnect after stop", async () => {
    const h = harness();
    await h.session.connect("openai");
    h.sockets[0].open();
    h.session.stop();
    h.sockets[0].drop();
    expect(h.timers.filter((timer) => timer.ms >= 500)).toHaveLength(0);
  });

  it("Gemini waits for setupComplete before opening the mic", async () => {
    const h = harness({}, geminiGrant);
    await h.session.connect("gemini");
    const socket = h.sockets[0];
    expect(socket.protocols).toEqual([]);
    socket.open();
    await flush();
    expect(socket.sent[0]).toEqual({ setup: { model: "models/gemini-4-live" } });
    expect(h.micRates).toEqual([]);
    socket.receive({ setupComplete: {} });
    await flush();
    expect(h.micRates).toEqual([16000]);
  });

  it("refuses to start while voice stays on this device", async () => {
    const h = harness({ settings: () => ({ stt: "local-whisper", whisperUrl: "http://127.0.0.1:8178/v1", language: "", speakReplies: false, liveProvider: "openai" }) });
    await expect(h.session.connect("openai")).rejects.toThrow(/Voice stays on this device/);
    expect(h.fetchSession).not.toHaveBeenCalled();
    expect(h.sockets).toHaveLength(0);
    expect(h.session.current().state).toBe("error");
  });

  it("reads the local-STT setting from storage by default", async () => {
    localStorage.setItem(PILOT_VOICE_KEYS.stt, "local-whisper");
    const h = harness({ settings: undefined });
    await expect(h.session.connect("gemini")).rejects.toThrow(/streams your microphone/);
  });

  it("a failed first session fetch reports plainly and stays off", async () => {
    const h = harness({ fetchSession: async () => { throw new Error("Live needs an API key for OpenAI."); } });
    await expect(h.session.connect("openai")).rejects.toThrow(/API key/);
    expect(h.session.current()).toMatchObject({ state: "error", message: "Live needs an API key for OpenAI." });
    expect(h.sockets).toHaveLength(0);
  });
});
